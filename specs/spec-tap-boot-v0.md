# TAP Boot v0 Specification

## Philosophy

`tap_boot`-style booting is how a TAP instance goes from a fresh database to a usable, populated, self-describing instance — **declaratively, deterministically, and with zero human interaction**. Before `tap_boot`, that journey was split between a flat collector-only boot profile (`tap_cares`' `fire_boot_collectors`) and `scripts/spawn-session.sh`, which did the *actual* ordered standup in bash: migrate → `sync_auth` → `import_plugin_grift` → reconcile → fire collectors → `createsuperuser`. The orchestration lived in a dev shell script, so a customer standup had no declared, reproducible contract. **v0 (landed) closes that gap:** one `manage.py boot` command applies one boot profile in fixed phases, and `spawn-session.sh` calls it.

The core doctrine is:

> One bootloader applies one multi-section boot profile in fixed phases. The profile *is* the configuration: config-as-code, lights-out, zero-touch. Standup is the same path in dev and in a customer's environment.

Boot is **configuration-as-code**, not an interactive wizard. There are no prompts, ever. The profile declares the desired instance state; the bootloader makes it so, idempotently, and fails loud if the profile is malformed.

Boot config is **trusted at the same level as application code**. A privileged operator's boot profile may do powerful, destructive things — overwrite the instance keystone, hard-sync capabilities, deactivate users. The bootloader validates *shape* (schema) and *correctness* (idempotent convergence, ordering), but it does **not** sandbox the operator's intent. The guards exist to stop a malformed profile from silently bricking a zero-touch standup — they are anti-footgun, not anti-operator.

The complexity bar is a real, multi-plugin instance: bringing up a samsite-grade instance (auth + several interdependent plugins + an ordered collector pipeline) exercises enough of the machinery to prove it. We design to that bar and let it teach us where the model needs to bend — in particular, whether collector firing stays a distinct step or becomes something plugins own as they come online.

## Goals

|   |   |   |
| :---: | --- | --- |
| 1. | One Path | A single bootloader command is the canonical standup for both dev and customer instances. |
| 2. | Config As Code | The boot profile fully declares instance state; standup is zero-touch and lights-out. |
| 3. | Composable | Each capability app owns its profile section's schema and apply logic; the bootloader composes them. |
| 4. | Idempotent | Re-applying a profile converges; standup is repeatable and safe to re-run. |
| 5. | Ordered & Loud | Phases run in a fixed, safe order; the whole profile is validated before anything is applied; failures are loud. |

## v0 Scope (minimal-useful)

v0 builds the **minimal standup path**: a single `manage.py boot` command that runs the existing standup operations in fixed phases under the bootloader actor, replacing the ordered bash steps in `spawn-session.sh` (`req-boot-spawn-bridge`). This was `step-rampart-launch-ready`'s "clean instance bring-up" (that step is now Achieved) — one declarative, reproducible command, with the dev path being the seed of the operator path.

All boot logic — command, phase sequencing, boot context, profile handling, logging, and (when built) the section handlers + registry — lives in the **`tap_boot` app**, first in `INSTALLED_APPS`, depending on and calling the capability apps' reusable, boot-agnostic ops. The domain apps stay boot-agnostic: **no boot logic in `tap_grid`/`tap_auth`/`tap_cares`/`tap_plugins`.**

> **Status — v0 landed 2026-06-24.** `manage.py boot --profile <id>` runs `auth → population` and is what `spawn-session.sh` now calls (the old `sync_auth`/`import_plugin_grift`/`reconcile_collectors`/`fire_boot_collectors`/`createsuperuser` steps are gone; `fire_boot_collectors` is removed). The profile is the ordered-steps shape (`boot/<id>.boot.json`, version 1, `population.steps` of `seed-plugin`/`fire-collector`); `boot/core_dev.boot.json` (core + `grid_fixtures`, no collectors) is the plain-spawn default (2026-07-03 baseline flip, `req-boot-minimal-baseline`), and the former `base` seed-all union (renamed `test_all`) was the test/gate superset until tap#638 retired it; `boot/core_ci.boot.json` (core + the fixture plugins) is what CI boots. The samsite demo record re-homed into `tap-plugin-samsite` as an in-package record booted by pointer (2026-08-09, `req-boot-bootstrap-samsite-rehome` in `spec-tap-boot-bootstrap.md`). Boot-agnostic ops added/reused: `tap_auth.sync_auth` + new `tap_auth.ensure_initial_admin`, `tap_plugins.seeding.seed_plugin`, `tap_cares.reconcile_collector_nodes` + new `tap_cares.services.fire_collector_and_await`. Phases live as functions in `tap_boot/orchestrator.py` so each becomes a section-handler body when `req-boot-sections` lands. Covered by `tap_boot/tests/` and proven live on samsite (boto3 collector fired a real AWS pull; a missing-secret collector aborted loud). Deferred per below remain `Proposed`.

Deliberately **deferred until a real consumer drives the shape** (skepticism-of-overbuilding, per the Rampart roadmap):

- **App-registered section handlers + registry + per-section schema composition (`req-boot-sections`) and two-layer validate-before-apply (`req-boot-validate`)** — kept `Proposed` as the planned shape, but **not built in v0**. Their first consumer is the authN **Google OIDC provider configuration** (`req-tap-auth-providers`): that config will define the section + schema shape concretely, so it is built when authN lands, not guessed ahead of it. v0 implements the phases directly in the boot command; the structure is chosen so a phase's op-call becomes a handler body later — an additive refactor, not a rewrite.
- **Instance keystone generation (`req-boot-identity`)** — backlog, not critical path. In v0 the instance keystone comes from plugin GRIFT (the samsite bundle already lays down the "Samsite" keystone).
- **`--dry-run`/`plan`, the formal idempotency convergence contract (`req-boot-idempotent`), and a durable boot report (`req-boot-report`)** — deferred; v0 relies on the underlying ops being idempotent and on action logging.
- **Pre-boot stage, install section, pre-migrate snapshot, and boot-variable resolution (`req-boot-preboot`, `req-boot-install-section`, `req-boot-snapshot`, `req-boot-variable-resolution`)** — the installable-plugin path. **Implemented as the plugin-refactor MVP** (`tap/preboot.py`, 2026-07-01; `step-rampart-first-paying-customer`), paired with `req-tap-plugin-arch-install-registry`. The entrypoint now runs a settings-free pre-boot stage (install declared plugins → snapshot) before `migrate`, turning the old hardcoded-build/`migrate`-directly standup into a declared, profile-driven, recoverable install stage. Transition state: build-baked plugins still coexist in `INSTALLED_APPS`; the MVP is validated with the one migrated package-mode plugin (`genericom`), and the full samsite plugin-set migration to package-mode is the mechanical follow-on.

## Roadmap Alignment

This spec supports `plan/road-products.md`:

- `step-rampart-first-paying-customer` — now Superseded, and quoted here as the origin of the requirement rather than as a live fence — named the boot loader directly: *"expand to support plugins… boot profiles that you can load and will be smart enough to start up with all plugins and you'll need to figure out the auth system and what it means to self-configure (remember all those places where you hardcoded config in secrets files?)"* and *"Configuration… important settings can be added and set… initially stored as part of the boot profile."*
- It is the substrate `spec-tap-auth-v0.md` (`req-tap-auth-boot`) already assumes: an `auth` section in "the larger TAP boot profile" applied by a bootloader that composes per-app schema fragments. That bootloader is defined here.

## Prior Art

This spec follows well-trodden declarative-provisioning patterns rather than inventing boot machinery:

- **Kubernetes `kubectl apply`** — declarative desired-state that converges idempotently; re-applying the same manifest is a no-op. TAP's idempotent re-apply follows this.
- **Terraform** — config-as-code with `plan` (dry-run) before `apply`, and a hard line between *authoring* config and *applying* it. TAP's `--dry-run` and the boot-applies / authoring-is-separate split mirror this.
- **Helm values / Kustomize** — a single declarative document composed of sections owned by different concerns. TAP's multi-section profile + per-app section handlers mirror this, but composition lives in plain Python (app-registered handlers), not template/`$ref` machinery.
- **cloud-init / Ansible** — zero-touch, no-prompt provisioning from a declarative spec. TAP's lights-out doctrine mirrors this.
- **Django `migrate`** — idempotent forward application already runs in the container entrypoint; boot layers the instance-state convergence above migrations, not inside them.
- **Existing TAP machinery** — the `tap_cares` collector boot profile (`spec-dev-boot-collectors.md`), the `tap_grid` registry's duplicate-key guard (`tap_grid/registry.py`), and the `req-tap-auth-boot` auth-boot ordering are absorbed and generalized rather than replaced.

For the plugin-refactor additions (pre-boot stage, install section, snapshot, variable resolution), a further prior-art pass shaped the design:

- **NetBox plugin model** — splits `local_requirements.txt` (install: which packages, reproducible) from `PLUGINS` / `PLUGINS_CONFIG` (enable + configure, per-deployment). This is exactly TAP's `install`-vs-`population` separation (`req-boot-install-section`); NetBox's failure mode (a slug in `PLUGINS` never installed crashes the instance) is what TAP's static coherence guard prevents earlier.
- **Kubernetes `initContainers`** — declared in one Pod spec but executed as a distinct run-to-completion stage before the main containers; a failed init container means the main containers never start. TAP's pre-boot stage mirrors this: declared in the boot profile (`tap_boot`'s contract), executed before `manage.py boot` by a `tap/` wrapper, fatal-on-failure (`req-boot-preboot`).
- **Viper / Cobra config precedence** — the near-universal `flag > env > config-file > default` ladder for 12-factor apps, with the resolved config (plus provenance) as the single source of truth. TAP's boot-variable resolution adopts this shape (`req-boot-variable-resolution`); env-name mapping (prefix + `__` nesting) follows the Spring Boot / pydantic-settings convention.
- **Managed-database pre-upgrade snapshots** (RDS auto-snapshot before a major-version upgrade; the universal "back up before you migrate" discipline) — the restore point that makes forward-only migrations safe. TAP takes it in pre-boot while the DB is quiescent (`req-boot-snapshot`); `pg_dump` now, copy-on-write volume snapshot as the scale upgrade path.

## Relationship To Other Specs

- **Extended by `specs/spec-tap-boot-observability.md`.** The observability surfaces around this spec's contract: a collector-readiness preflight before population mutates (`req-boot-obs-preflight`), structured self-test checks on the abort path (`req-boot-obs-abort-detail`, extending `req-boot-abort-signal`'s reason), the durable per-run boot record that realizes `req-boot-report`'s deferred report + `req-boot-variable-resolution-3`'s promised provenance surface (`req-boot-obs-record`), and the dev-spawn presentation contract (`req-boot-obs-spawn-presentation`).
- **Extended by `specs/spec-tap-boot-bootstrap.md`.** This spec owns the profile *shape* and phase application (given a profile, stand the instance up). The bootstrap spec sits one level above and owns *where the profile comes from*: a single-command `--from <pointer>` that fetches a boot record out of a versioned plugin artifact (records ship as package data), selects among multiple records per plugin, and stages it as the active profile before pre-boot proceeds. `--from` subsumes `--boot-file`; the pointer resolves through `spec-tap-plugin-architecture.md`'s source machinery. Single-file boot → single-command boot (the netboot lineage).
- **Extended by `specs/spec-tap-boot-offline.md`.** A record declares `install.offline` (`req-boot-offline-declared`): a required pre-boot setting on this spec's ladder (`req-boot-variable-resolution`) with no built-in value, which makes the `install` section (`req-boot-install-section`) required in every record. It also makes every boolean boot setting refuse a word that is neither true nor false from any layer (`req-boot-offline-bool-values`), which retires the lenient environment boolean this spec once recorded as known and not changed.
- **Absorbs `specs/spec-dev-boot-collectors.md`.** Its collector-firing mechanics — firing via `run_collection`, sequential ordered firing, per-profile `on_failure`, opt-in selection — are preserved as the `fire-collector` step-type inside this spec's population phase. The standalone `fire_boot_collectors` framing is generalized into the bootloader; the collector spec's RIDs remain the detailed contract for *how a collector is fired*.
- **Provides the bootloader `req-tap-auth-boot` assumes.** The `auth` section is `tap_auth`'s registered section handler; the auth-boot ordering (capability sync → protected group sync → built-in actor sync → initial admin → provider validation/build → provider/domain deactivation) is that handler's internal apply sequence, run within this spec's `auth` phase.

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-boot-app | [Bootloader Ownership](#bootloader-ownership) | Implemented | **v0.** One `manage.py boot`; all boot logic lives in `tap_boot`, which calls capability-app ops |
| req-boot-profile | [Multi-Section Profile](#multi-section-profile) | Implemented | **v0 (minimal).** One profile drives standup (plugins to seed + collectors to fire) via the `population` section; app-owned multi-section composition deferred |
| req-boot-preboot | [Pre-Boot Stage](#pre-boot-stage) | Implemented | **Plugin-refactor MVP (`tap/preboot.py`).** Settings-free entrypoint stage (install plugins → snapshot) before `migrate`; `tap_boot` owns the contract, the `tap/` wrapper executes it. Validated with the one package-mode plugin (`genericom`); `manage.py boot` stays at spawn-time (not relocated into the entrypoint) — deliberate, to avoid collector re-fire on every restart |
| req-boot-install-section | [Install Section](#install-section) | Implemented | **Plugin-refactor MVP.** Profile `install` section (desired plugin set), separate from `population`; static coherence guard in pre-boot. During the transition, build-baked plugins coexist (a `BUILD_BAKED_PLUGIN_SLUGS` transition set, kept honest against `INSTALLED_APPS` by test); the runtime availability half already exists via `resolve_tap_plugin` (`req-boot-population-4`). Full samsite package-mode migration is the follow-on |
| req-boot-web-section | [Web Section](#web-section) | Implemented | **Ruled + built 2026-09-08 (tap#340).** Profile top-level `web` section owned by `tap_web` (as `auth` is by `tap_auth`); v0 carries one operator decision as a verified pair — `landing_entity_id` (identity) + `landing_slug` (asserted check) — read settings-free at import time and verified fail-closed after population. No grid node: the `LandingPage` type is dropped by the same ruling. Contract in `spec-web-page.md` `req-web-page-landing`; this row is the composition point |
| req-boot-web-branding | [Web Branding](#web-branding) | Implemented | `web.branding` in the profile names the instance (`name`) and points at an SVG glyph shipped in a plugin's static directory (`glyph.plugin` + `glyph.path`); env wins over profile; a missing or unusable glyph falls back to the text name with a warning, never an abort |
| req-boot-ai-section | [AI Section](#ai-section) | Implemented | **Owner ruling 2026-12-07.** Profile top-level `ai` section owned by `tap_ai`; v0 carries the four agent tool bounds of `req-tap-ai-bounds` under `ai.bounds`, each on the boot-variable ladder (env `TAP_BOOT_AI__BOUNDS__<NAME>` > profile > absent), read settings-free into `TAP_AI_BOUNDS` and recorded with provenance. Absent is unset, never a default; only the dev agent record declares values |
| req-boot-minimal-baseline | [Minimal Core Baseline](#minimal-core-baseline) | Implemented | **Baseline flip + lean-boot gate landed 2026-07-03.** `core` (zero plugins) is the product baseline; `core_dev` (core + the three core-suite fixtures, install-only; tap#1753) is the default a plain spawn / the entrypoint boots; `base` was renamed → `test_all` (the test/gate union, since retired with tap#638; CI boots `core_ci`). Replaces `base = install-everything`, which does not scale and becomes unwritable once plugins live in their own repos. `core` is kept **honestly** bootable in isolation by the **lean-boot independence gate** (`scripts/gate-lean`, `req-dev-validation-lean-boot`): a fresh, lean-installed stack that catches core→plugin-dep import leakage (the `requests`/`jwt` class) the full-venv cold-boot gate cannot |
| req-boot-snapshot | [Pre-Migrate Snapshot](#pre-migrate-snapshot) | Implemented | **Plugin-refactor MVP.** `pg_dump -Fc` full snapshot before `migrate`, switch defaults true, verify via `pg_restore --list`; restore is a human action; callable `tap/` primitive; dev disables via env (spawn writes it into `.env.local`). Volume-snapshot upgrade path still deferred |
| req-boot-schema-from-models | [Schema From Models](#schema-from-models) | Implemented | **tap#1258.** An EMPTY database is built from the models and every migration recorded as applied (`manage.py migrate_from_models`); any other database migrates normally. Boot variable `install.schema_from_models`, default true for every install since the 0.6.0 compatibility break (D3). Tests build from the models too; one CI lane replays the real migrations and proves parity, on every change that could break them and on every release |
| req-boot-schema-floor | [Schema Floor Preflight](#schema-floor-preflight) | In Development | **0.6.0 compatibility break (PR# 1397 - tap).** Before the boot chooses a road, one preflight reads `django_migrations` and refuses a database whose TAP-owned apps record migrations and none of their `0001_baseline` lineage, naming the floor (`COMPAT_FLOOR`) and the reload command. Lands with the migration reset that generates the baselines |
| req-boot-reset-baselines | [Migration Reset To One Baseline](#migration-reset-to-one-baseline) | In Development | **0.6.0 compatibility break (PR# 1397 - tap), D4 and D13.** Every in-repository TAP app's chain is deleted and one `0001_baseline` generated from the models, with no `replaces`, by one rerunnable command (`scripts/reset-baselines`) that refuses, before deleting anything, a chain the models disagree with or a migration effect the models cannot carry and no one has classified |
| req-boot-shallow-reload | [Shallow Reload For Migrate](#shallow-reload-for-migrate) | Implemented | **tap#1275.** Inside `manage.py migrate`'s forward plan, a migration operation re-renders only the model it touched (and its subclasses) and repoints the models that refer to it, instead of re-rendering every model that shares a foreign key target with it; Django's own reload wherever that narrow case does not hold. `TAP_MIGRATE_SHALLOW_RELOAD=0` turns it off. The from-zero parity lane proves it against stock |
| req-boot-upgrade-parity | [Upgrade Parity](#upgrade-parity) | Implemented | **tap#1397, the 0.6.0 plan's D6.** `tap.schema_parity --upgraded` upgrades a POPULATED source in place, twice (stock and shallow reload), beside a fresh model-built head, and checks the schema and the meaning apart: every row kept, column for column, timestamps included, outside the columns a migration declares it transforms or drops (`tap_transforms`). The populated fixture is written through the service and GRIFT surface and versioned. core-ci's `upgrade` lane mints it with the supported release's own code on that release's own images and upgrades it to head, nightly, on dispatch, on an upgrade trigger and on every release; plugin CI's upgrade road does the same over a plugin's tables (tap#1420) |
| req-boot-release-tagged-last | [Releases Are Tagged Last](#releases-are-tagged-last) | Implemented | **tap#1683 (Q100, Q103).** The release-please merge starts `publish-release-tags.yml`; the four core_ci lanes, the CVE gate, the attestation gate and the retag run on the untagged commit, and only then does the workflow's last job, with its own `GITHUB_TOKEN`, create the `vX.Y.Z` tag and the latest GitHub release and mark the release PR tagged. release-please is told not to tag tap (`skip-github-release`, which org-bots also reads as tap's "tags itself" marker). The release PR is CVE-scanned on every update through `gate` |
| req-boot-search-role | [Search Read-Only Role Provisioning](#search-read-only-role-provisioning) | Implemented | **Post-migrate.** Idempotent boot step provisions the dedicated `search_readonly` DB role, grants it `SELECT` on only the searchable + spine tables (grant set derived from the model layer via `tap_grid/grid_tables.py`), and pins its resource GUCs (`statement_timeout`/`lock_timeout`/`temp_file_limit`/`work_mem`); realizes `req-grid-search-readonly-role.sec` + `req-grid-traversal-exec-resource-bounds.sec` |
| req-boot-variable-resolution | [Boot Variable Resolution](#boot-variable-resolution) | Implemented | **Plugin-refactor MVP, flag layer built 2026-12-13 (tap#1910).** Ladder flag > env > profile; one settings table (`tap/boot_settings.py`); `--set <section>.<key>=<value>` on the command that reads the setting, refused elsewhere; `TAP_BOOT_<SECTION>__<KEY>` env mapping; resolve-once + provenance. Empty-env-as-absent guard (compose materializes unset `${VAR:-}` as `""`) |
| req-boot-sections | [App-Registered Section Handlers](#app-registered-section-handlers) | Proposed | **Deferred** to first consumer (authN Google OIDC config); handlers/registry live in `tap_boot` |
| req-boot-validate | [Validate Before Apply](#validate-before-apply) | Proposed | **Deferred** with `req-boot-sections`. v0 keeps only: schema shape + unknown plugin/collector key fails loud |
| req-boot-phases | [Fixed Phase Order](#fixed-phase-order) | Implemented | **v0: auth → population** (bootloader resolved in auth, bound for population); fuller order is future |
| req-boot-population | [Population Phase](#population-phase) | Implemented | **v0.** Ordered seed-plugin / fire-collector; unknown plugin/collector/bundle aborts before any mutation |
| req-boot-collector-timeout | [Collector Await Timeout](#collector-await-timeout) | Implemented | **v0.** Per-`fire-collector`-step `timeout_seconds` (default 90s); per-collector default is backlog |
| req-boot-collector-criticality | [Per-Collector Boot Criticality](#per-collector-boot-criticality) | Proposed | **Backlog.** Per-`fire-collector`-step criticality overriding the profile-wide `on_failure`; auth-parity with per-provider `critical_for_boot` |
| req-boot-identity | [Identity Section](#identity-section) | Proposed | **Backlog, not critical path.** Generate a keystone only if none exists; v0 keystone comes from plugin GRIFT |
| req-boot-idempotent | [Idempotent Re-Apply](#idempotent-re-apply) | Implemented | **v0 principle** (ops are idempotent; seed + admin re-apply tested); formal convergence contract deferred |
| req-boot-trust | [Config-As-Code Trust Model](#config-as-code-trust-model) | Implemented | **v0.** Boot config is code-level-trusted; guards are anti-footgun, not anti-operator |
| req-boot-record-operator | [The Record Is The Operator's Voice](#the-record-is-the-operators-voice) | Proposed | **Owner ruling 2026-12-13, Q79a.** On an install nobody logs in to, a record's declaration is the operator's decision: only for decisions a named field carries, each recorded as the record's act (tap#1903) |
| req-boot-api-routes | [Routes On From The Record](#routes-on-from-the-record) | In Development | **Owner ruling 2026-12-13, Q79c.** A top-level `api.routes` list names the `tap_api` mounts that serve non-session credentials; boot switches them through the same preflight as the command and records the record as the actor (tap#1905) |
| req-boot-secrets | [Secret References Only](#secret-references-only) | Implemented | **v0.** Profiles reference `TAP_SECRETS_ROOT` keys / env, never embed secrets; missing secret fails loud at apply |
| req-boot-required-secrets | [Required Secrets Declaration](#required-secrets-declaration) | Implemented | **Built 2026-08-09** (design locked same day). Top-level `required_secrets` manifest (envelope identity `scope`/`key`/`kind` + least-privilege `note`) plus bare `"scope:key"` consumption refs on population steps; two fail-loud coherence rules (every ref resolves; no entry orphaned by enabled steps) make the dual declaration a checked guard, not a drift point; presence + kind verified **offline** in the population preflight before the live self-tests (`req-boot-obs-preflight`). The host-/provisioning-readable half of the credential story — what the live self-test (in-container, network) cannot provide |
| req-boot-spawn-bridge | [Spawn Bridge](#spawn-bridge) | Implemented | **v0.** `spawn-session.sh` calls the bootloader; dev == customer standup |
| req-boot-report | [Boot Logging](#boot-logging) | Implemented | **v0.** Boot logs actions with secrets redacted; durable report deferred |
| req-boot-abort-signal | [Standup Abort Signal](#standup-abort-signal) | Implemented | **Landed 2026-07-03.** Boot is the first consumer of the logging `ABORT` signal (`req-tap-logging-abort-signal`): preboot/migrate/boot fatal paths emit it and `spawn-session.sh` fast-fails on it (or on the container exiting) instead of the 300s readiness timeout |

---

### Bootloader Ownership
----
RID: `req-boot-app`  

Status: `Implemented`

A single bootloader command is the canonical path that stands a TAP instance up from a fresh, migrated database to a usable, populated, self-describing instance. It is a platform capability, not a plugin.

#### Implementation

- The bootloader is an explicit `manage.py` command (e.g. `manage.py boot`), not silent app-startup mutation.
- It owns: profile resolution and load, full-profile validation, fixed phase sequencing, per-section dispatch to registered handlers, idempotent application, and action logging.
- It does **not** own provider/auth/collector internals — each is owned by its capability app's section handler (`req-boot-sections`). The bootloader is the orchestrator and the contract enforcer.
- **Code home: the `tap_boot` app owns all boot logic.** Everything boot — the `manage.py boot` command, profile handling, the boot context (`tap_bootloader` actor resolution + per-run state), phase sequencing, action logging, and (when built, `req-boot-sections`) the section handlers + their registry — lives in the first-party `tap_boot` app. `tap_boot` sits first in `INSTALLED_APPS` and depends on the capability apps, calling their reusable, boot-agnostic ops (`tap_auth.sync_auth`, the `tap_grid` service layer, `tap_cares` collector firing / reconcile, the plugin GRIFT import path). **No boot logic lives in `tap_grid`/`tap_auth`/`tap_cares`/`tap_plugins`** — the dependency direction is one-way (`tap_boot → everything`), which is also why the section-handler base/registry live in `tap_boot`, not `tap_grid` (nothing below boot imports them). Same rationale as `tap_auth`: a cross-cutting management plane deserves a named app.
- Database migrations remain in the container entrypoint (idempotent, safe to re-run) and are a precondition of boot, not a boot phase.
- The bootloader is the canonical standup for **both** dev (`spawn-session.sh`, `req-boot-spawn-bridge`) and customer deployments, so the path is dog-fooded continuously before a customer sees it.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-app-1 | Explicit Command | Proposed | Boot is an explicit `manage.py` command, not startup-time mutation. | |
| req-boot-app-2 | Single Orchestrator | Proposed | One bootloader owns sequencing, validation, and dispatch; sections own their internals. | |
| req-boot-app-3 | Canonical Standup | Proposed | The same bootloader path is used for dev and customer standup. | |
| req-boot-app-4 | tap_boot Code Home | Proposed | All boot logic — command, sequencing, boot context, profile handling, logging, and (when built) section handlers + registry — lives in `tap_boot`; domain apps expose boot-agnostic ops that boot calls; no boot logic in other apps. | |

---

### Multi-Section Profile
----
RID: `req-boot-profile`  

Status: `Implemented`

A boot profile is a single config-as-code document composed of named sections.

#### Implementation

> **v0 (minimal):** the profile drives standup with the plugins to seed + collectors to fire (≈ today's flat `boot/<id>.boot.json`, e.g. `boot/core_ci.boot.json`, or an in-package record like samsite's) plus minimal admin info. Named, app-owned sections composed from per-app JSON-Schema fragments (below) are the planned shape but are **deferred** to their first consumer (`req-boot-sections`); v0 does not compose per-app schemas.

- A profile is a version-controlled file, selected `--profile` > `TAP_BOOT_PROFILE`. **A profile is required by default**: a missing one fails loud, so a deployment never silently starts empty-but-apparently-healthy because `TAP_BOOT_PROFILE` was accidentally omitted. The single escape hatch is an explicit `--allow-empty`, an opt-in to an auth-only, no-outbound standup. (This collapses the earlier two-mode framing — dev no-op vs deploy-required — into one rule: requiring a profile is the safe default *everywhere*, and an intentional empty standup is always explicit. One flag, no inverted `--require-profile`.)
- v1 sections: `identity`, `auth`, `population`. The section set is open — any capability app may register a section (`req-boot-sections`).
- **`identity` is required (tap#1731).** Every record declares the installation's identity: `grid_id` (`"mint"`, a named UUIDv7, or `"environment"`) and `secret_key` (`"mint"`, a pointer `{"secret": "<scope>:<key>"}` naming a `secrets` entry of kind `django_secret_key`, or `"environment"`); neither has a default. Development and CI records declare `"environment"` for both. The contract, the initializer road it selects and the grid-id guard are [`req-tap-bake-identity-declared`](spec-tap-baked-instance.md#the-record-declares-the-identity); the schema (`tap_boot/schemas/boot.schema.json`) carries the same rules in its descriptions. A record without the block fails at the entrypoint, at settings and at load. The pointer is the consumer of its `secrets` entry for the coherence rules (`req-boot-required-secrets-3`/`-4`). This is the installation's identity, not the keystone [`req-boot-identity`](#identity-section) once reserved the word for; a generated keystone, if built, takes another key.
- The profile supersedes the flat collector-only profile shape: the existing collector list becomes the `fire-collector` steps of the `population` section (`req-boot-population`).
- A profile carries only declarative state and secret *references* (`req-boot-secrets`), never secret values.
- Each section's shape is defined by its owning app's mandatory JSON Schema fragment; the profile as a whole is the composition of those fragments plus a thin bootloader-owned envelope (version, profile metadata, section ordering-within-population).
- A profile with no `population` steps is a safe, no-network standup: identity and auth, plus the local reconcile that gives each installed plugin's collectors their grid nodes. Nothing is fired. Without the reconcile, a step-less profile such as `core_dev` installs collectors the grid cannot see (tap#1010). `--allow-empty` (no profile) stays auth-only.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-profile-1 | Named Sections | Proposed | A profile is a document of named sections, not a flat list. | |
| req-boot-profile-2 | Supersedes Flat Profile | Proposed | The collector-only profile is absorbed as the population fire-collector steps. | |
| req-boot-profile-3 | References Not Secrets | Proposed | Profiles contain only declarative state and secret references. | |
| req-boot-profile-4 | Opt-In Outbound | Implemented | An explicit `--allow-empty` (no profile) is an auth-only standup that reaches out to nothing. Its only grid write is the dimension vocabulary, core's and each installed plugin's dimension bundle (`req-boot-phases-5`), a local import. | |
| req-boot-profile-5 | Profile Required By Default | Implemented | Boot requires an explicit profile by default; a missing profile fails loud (single escape hatch: `--allow-empty`), never a silent empty-but-healthy start. No inverted `--require-profile` flag. | |
| req-boot-profile-6 | Step-Less Profile Reconciles Collectors | Implemented | A profile with no population steps still reconciles collector grid nodes for every registered collector, as the bootloader, and fires none. `--allow-empty` writes no collector node. | |

---

### Pre-Boot Stage
----
RID: `req-boot-preboot`  

Status: `Proposed`

Plugin installation and the pre-migrate snapshot run in a **pre-boot stage** in the container entrypoint — *before* `migrate` and before `manage.py boot`. Both must precede Django importing settings: install *generates* the plugin settings (`TAP_PLUGINS`), and the snapshot must predate any schema change to be a valid restore point.

#### Implementation

> **Plugin-refactor — not built in v0.** The v0 entrypoint already runs `uv sync → migrate → manage.py boot`; this generalizes the "migrations are a precondition of boot, not a boot phase" rule (`req-boot-app`) into a named pre-boot precondition slot. Landed with the plugin refactor, whose fence was `step-rampart-first-paying-customer` (now Superseded), paired with `req-tap-plugin-arch-install-registry`.

- **Settings-free, so it cannot live in `tap_boot`.** Pre-boot runs before Django reads settings — indeed it *generates* part of them — so it cannot be a Django app or a `manage.py` command. Its logic is a settings-free Python module the entrypoint invokes; per the avoid-app-interdependency posture it lives in **`tap/`** (app-neutral, import-safe), reading the boot profile as plain JSON. The install/packaging mechanics it calls (uv resolution, `tap.plugins` entry-point discovery, the plugin registry/report) are owned by `spec-tap-plugin-architecture.md` (`req-tap-plugin-arch-install-registry`); pre-boot is the boot-profile-side *executor* of the install set.
- **`tap_boot` owns the contract, not the pre-Django execution.** The boot profile (a `tap_boot` document) declares the install set (`req-boot-install-section`) and the snapshot switch (`req-boot-snapshot`); the `tap/` wrapper executes them. This is the Kubernetes `initContainers` shape — declared in one spec, executed as a distinct run-to-completion lifecycle stage before the main process. The boot **phase** order (`req-boot-phases`) is unchanged; pre-boot sits *before* `manage.py boot`, which is exactly what its name encodes (and disambiguates it from the in-`boot` `bootstrap` phase).
- **Entrypoint ordering:** `[cache-seed] → uv sync → pre-boot (install plugins → [switch] snapshot DB → verify) → migrate → manage.py boot (auth → population)`. (The optional cache-seed step copies the image's pre-compiled wheel cache into an empty uv-cache volume — a speed optimization only; the phase contract is unchanged.)
- **Reboot stability.** Pre-boot is idempotent and fast on reboot: an already-installed plugin set is a no-op (no re-pull), satisfying "a container that already has its plugins just works." The install report / registry is the idempotency oracle (`req-tap-plugin-arch-install-registry`). In the dev flow the entrypoint's `uv sync --all-packages` is exact on purpose: it uninstalls every distribution outside `uv.lock` once the sync succeeds, ahead of the FIPS self-check and pre-boot, so the `.pth` startup hooks an undeclared package installed do not run in those (it removes the files a distribution's install record lists; a file placed in site-packages outside any distribution is not uv's to remove, and the venv is reset whenever the image changes; when uv's cached interpreter info is cold, uv itself starts the venv Python to query it before uninstalling, which is Issue# 1573 - tap), not even at the FIPS self-check that precedes pre-boot (Issue# 1551 - tap; an `--inexact` sync was tried and reverted for that reason). That sync also removes the declared package-mode plugins, so pre-boot reinstalls them on every dev boot. The reinstall needs no network: pre-boot runs each install with `--offline` first, so uv reads only its cache, and retries with the network only on a cache miss (a first boot, a new dependency); any other failure is reported as it stands, and a wheelhouse install, air-gapped by design, gets one attempt, `--offline` as well as `--no-index`. A pinned git source rebuilds from the cache, and an editable or path source whose backend is `hatchling.build` builds with `--no-build-isolation-package` (its own distribution only, so its dependencies keep their isolated builds) when the venv satisfies its `[build-system] requires`, which the `dev` group's locked hatchling, hatch-vcs and editables do for the org's plugins. A source the venv does not satisfy keeps an isolated build and logs that it needs the index. A uv failure that was name resolution says so in its abort (Issue# 1543 - tap).
- **Failure is fatal — abort the whole standup.** An install / identity-mismatch / uv-resolve failure, or a snapshot failure while the switch is on, aborts pre-boot loud; the entrypoint never reaches `migrate` or `boot`. Because pre-boot runs *before* `migrate`, such an abort leaves the database untouched (the same "abort before any mutation" guarantee `req-boot-population-4` gives, extended to schema).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-preboot-1 | Settings-Free Entrypoint Stage | Implemented | `tap/preboot.py` (`python -m tap.preboot`) runs in `docker/entrypoint.sh` before `migrate`; a settings-free, django-free module, not a Django app or `manage.py` command. | |
| req-boot-preboot-2 | Contract In tap_boot, Execution In tap/ | Implemented | The profile declares the install set + snapshot switch (`tap_boot` schema); `tap/preboot.py` executes them. Boot phase order unchanged. | |
| req-boot-preboot-3 | Reboot Is A No-Op | Implemented | `is_satisfied()` skips an already-installed plugin (git: installed PEP 610 `commit_id` equals the pinned `commit` — a tag-only entry never matched and reinstalled every boot until it pins one, `req-boot-bootstrap-install-commit-pin`; editable/path: present). Validated: a re-run logs "already satisfied — no-op". In the dev flow the exact boot sync removes package-mode plugins first, so there the reinstall happens every boot, offline (see Reboot stability; Issue# 1551 - tap). Do not make the dev sync `--inexact` to restore the no-op there: that lets undeclared code run before pre-boot (Issue# 1568 - tap). | Offline `wheelhouse` idempotency (dist present at the wheel version) lands with `req-tap-plugin-arch-sources-6` |
| req-boot-preboot-4 | Failure Aborts Before Migrate | Implemented | Install/identity/guard/snapshot failure raises `PrebootError` → non-zero exit; the entrypoint aborts before `migrate` (DB untouched). Validated via an incoherent profile. | |

---

### Install Section
----
RID: `req-boot-install-section`  

Status: `Implemented`

The boot profile gains an `install` section — the desired plugin set — kept **separate** from `population`.

#### Implementation

> **Plugin-refactor — not built in v0.** The install/packaging side is `req-tap-plugin-arch-install-registry`; this requirement owns the boot-profile-side declaration and the cross-section drift guard.

- **Two sections, two questions.** `install` declares *which plugins go on the instance* — uniform for everyone who runs that plugin: TAP slug, source provenance, credential reference for private sources, enabled surfaces, install mode (package/checkout). `population` declares *how this deployment orders, seeds, and fires them* — highly deployment-specific. This is the well-trodden separation: NetBox splits `local_requirements.txt` (install) from `PLUGINS`/`PLUGINS_CONFIG` (enable/configure); Terraform splits `required_providers` (pinned, reproducible) from the resource/ordering graph. Install is reproducible-and-shared; ordering/firing is per-deployment.
- **One document, two readers, two times.** The `install` section is consumed by the pre-boot wrapper (pre-Django, `req-boot-preboot`); `population` is consumed by `manage.py boot`. The wrapper reads `install` as plain JSON before settings exist; it is therefore *not* a `req-boot-sections` handler (those register at Django `ready()` and run inside the boot command).
- **Identity boundaries.** `install` entries carry the TAP `slug` + source provenance + mode; the Python distribution/package name, `app_config`, and `tap.plugins` entry-point key remain the packaging concern (`req-tap-plugin-arch-install-registry` Identity Boundaries). The section declares *what TAP wants*; uv/packaging/discovery resolves *how it is obtained*.
- **Required.** Every record has an `install` section, because every record declares `install.offline` ([`spec-tap-boot-offline.md`](spec-tap-boot-offline.md) `req-boot-offline-declared`, Q347b). A record for an instance whose plugins are all baked into the build carries `"install": {"offline": false}` (or `true`) and no plugins; until that requirement, such a record could omit the section.
- **Drift between the two sections — a two-layer guard** (both fail loud, neither silent):
  1. **Static profile-coherence (pre-boot, pre-migrate):** every plugin slug referenced in `population` also appears in `install`. Document-level — no DB, no registries — so it runs *before* `migrate` and catches the common authoring drift ("named it in population, forgot to add it to install") before any schema change, so the migrate-then-fail-in-population path never triggers for it. Because it is about the profile *document*, it survives a future `population` refactor untouched.
  2. **Runtime availability (boot, pre-population):** every plugin a `population` step names is actually installed, registered, and migration-applied — extends `req-boot-population-4`'s in-memory pre-resolution ("abort before any grid mutation"). This is the runtime readiness check; it lives with `population` (and moves with it when `population` is refactored).
- These are genuinely *different* checks (document coherence vs runtime readiness), so two homes is correct, not a smell. NetBox's own failure mode — a slug in `PLUGINS` that was never installed crashes the instance — is exactly what layer 1 prevents, earlier and louder.
- **Declared-vs-actual reconciliation (pre-boot, a third axis).** The two guards above reconcile the profile's *own* sections (`install` ↔ `population`). A separate axis reconciles the `install` section (declared desired set) against what is *actually installed on disk* (the `tap.plugins` entry points in the venv). The *missing* direction — declared+enabled but not installed — is already fatal in the entry-point identity check (`req-boot-preboot`). The reconciliation guard closes the *other* direction: a package-mode distribution installed but named by **no** enabled `install` entry — a stale install left from a prior profile, a plugin the profile `enabled: false`-d but never uninstalled, or an undeclared/manually-installed plugin. Loading undeclared code at standup is exactly the supply-chain surface the declared-vs-actual security posture guards, so it **fails closed** (`spec-security-posture.md` `req-sec-cheap-edges`: over-restriction relaxes cheaply, omission retrofits expensively). It is scoped to package-mode plugins by construction (build-baked plugins carry no `tap.plugins` entry point). In the normal entrypoint flow `uv sync --all-packages` prunes package-mode dists before pre-boot reinstalls the enabled set, so extras are normally zero; a non-empty set is real venv/profile drift. The sync stays exact for this reason as well: it removes undeclared code ahead of the FIPS self-check and pre-boot, which no pre-boot step can (except where uv itself starts the venv Python first, Issue# 1573 - tap) (Issue# 1551 - tap; Issue# 1568 - tap). This is the load-path guard; the richer human-facing declared-vs-installed-vs-loaded view is the deferred registry/report (`req-tap-plugin-arch-install-registry-3/-5`), not this abort-path check.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-install-section-1 | Install Separate From Population | Implemented | `install` (plugins[] + snapshot switch) is a distinct profile section from `population`; both in `tap_boot/schemas/boot.schema.json`. | |
| req-boot-install-section-2 | Pre-Boot Reads Install | Implemented | `tap/preboot.py:read_profile` reads `install` as plain JSON before Django; not a `req-boot-sections` handler. | |
| req-boot-install-section-3 | Static Coherence Guard | Implemented | `static_coherence_guard` fails loud pre-migrate if a `population` seed-plugin slug is neither in `install` nor build-baked. | |
| req-boot-install-section-4 | Runtime Availability Guard | Implemented | The registered-check half is `resolve_tap_plugin` in boot pre-resolution (`req-boot-population-4`); a package-mode `population` slug not installed → not in TAP_PLUGINS → not registered → fails loud. Migration-applied depth remains a thin future extension. | |
| req-boot-install-section-5 | Install Reconciliation Guard | Implemented | `reconciliation_guard` fails closed if a package-mode plugin is installed (exposes a `tap.plugins` entry point) but is not a declared+enabled `install` entry — undeclared code must not load at standup (declared-vs-actual, `req-sec-cheap-edges`). The inverse (declared but not installed) is already fatal in the entry-point identity check. | |

---

### Web Section
----
RID: `req-boot-web-section`

Status: `Implemented`

The profile's top-level `web` section is `tap_web`'s, the way `auth` is `tap_auth`'s: the
bootloader's schema asserts its shape and documents each field; the owning app reads it. v0
carries one operator decision as two flat scalars, required together:

- `web.landing_entity_id` — the entity UUID of the Page the root URL redirects to: the identity.
- `web.landing_slug` — that page's slug as the operator asserts it: an independently asserted
  check the boot verifies against the live page (the digest pattern), never a second key.

Contract and rationale live in `spec-web-page.md` `req-web-page-landing` (ruled 2026-09-08,
tap#340: an operator decision written where a reviewer sees it, by identity not by slug, with no
grid node and no fallback). This requirement is the composition point:

- **Read** the way the `auth` section is: a settings-free reader (`tap_web/boot.py`, mirroring
  `tap_auth/boot.py`) folds the pair plus provenance into settings at import time
  (`TAP_WEB_LANDING`), tolerant of a bad file so a malformed profile cannot crash settings import
  — the boot phase's schema validation is the strict guard. Each key is a boot variable riding the
  env > profile > default ladder (`req-boot-variable-resolution`; env keys
  `TAP_BOOT_WEB__LANDING_ENTITY_ID` / `TAP_BOOT_WEB__LANDING_SLUG`, empty string = absent) and is
  recorded with provenance in the boot record.
- **Verify, fail closed.** After population (the pages now exist), boot runs
  `tap_web.page.resolve_landing()` and aborts the standup on a **wrong** declaration —
  malformed UUID, no live page of that id, or live slug ≠ asserted slug — naming every value in
  the abort. Over-restriction relaxes cheaply; a wrong root shipping silently does not. An
  **undeclared** pair is not an abort: the profile ships no landing page (core, core_dev, core_ci,
  soak), boot logs it, the root renders the placeholder, and the probe reports
  `web.landing.undeclared` — there is no fallback and no grid node to fall back to.
- The derived dev-workspace profile (`spec-dev-plugin-workspace.md`) copies the base record
  whole, so the pair survives derivation and a session's local override is a gitignored edit of
  the `__dev` copy — which is how an instance plugin (git-serious double-tap) takes the root from
  the product it layers on: politely, in the operator's file.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-web-section-1 | Schema Documents The Pair | Implemented | `tap_boot/schemas/boot.schema.json` declares `web` (object, no unknown keys) with `landing_entity_id` (UUID string) and `landing_slug` (leading-slash string), each described, required together (`dependentRequired`). | |
| req-boot-web-section-2 | Read Settings-Free | Implemented | `tap_web/boot.py` reads the pair from `boot/<profile>.boot.json` with no Django import and returns `None`, with a warning, on a bad file. | Same boundary as `tap_auth/boot.py`. |
| req-boot-web-section-3 | Env Overrides Profile | Implemented | `TAP_BOOT_WEB__LANDING_ENTITY_ID` / `TAP_BOOT_WEB__LANDING_SLUG` set in the environment win over the profile values with provenance `env`; the empty string counts as absent. | `req-boot-variable-resolution`. |
| req-boot-web-section-4 | Verified After Population, Fail Closed | Implemented | A profile whose pair is malformed, names no live page, or asserts a slug the live page does not have aborts the boot after population with a message naming the configured and live values; an undeclared pair logs and continues; the pair is in the boot record with provenance. | |
| req-boot-web-section-5 | Shipped Records Decide | Implemented | Every shipped profile that boots a product landing page names the pair (git_serious's record); profiles that ship no landing page (core, core_dev, core_ci, soak) declare none and are documented as placeholder-rooted. | Pairs with `req-web-page-landing-15`. |

### Web Branding
----
RID: `req-boot-web-branding`

Status: `Implemented`

The profile's `web` section also carries the instance's presentation identity: a display **name** and an optional **glyph**, an SVG mark shipped in a plugin's static directory that the header shows in place of the name's text. The first use is the RAMPART product, whose glyph is a rampart.

```json
"web": {
  "branding": {
    "name": "RAMPART",
    "glyph": { "plugin": "rampart_20x", "path": "glyphs/rampart.svg" }
  }
}
```

#### Implementation

- `web.branding.name` is the instance's display name: the `<title>` suffix, the accessible name of the header mark, and the text shown when there is no glyph. It replaces what `TAP_PRODUCT_NAME` carried.
- `web.branding.glyph` is optional and names the file by `plugin` (the plugin slug whose static directory ships it) and `path` (relative to that plugin's static directory, which is `<app>/static/<plugin>/`, the namespaced folder every plugin already ships its assets under; the file is served at `/static/<plugin>/<path>`). A glyph is never a URL, an absolute path or a path containing `..`: a pointer into a plugin, not a way to reach anywhere else.
- The schema (`tap_boot/schemas/boot.schema.json`) declares the block, each field described, no unknown keys, and `glyph.plugin` and `glyph.path` required together.
- Each of `name`, `glyph.plugin`, `glyph.path` is a boot variable on the usual ladder (`req-boot-variable-resolution`): environment over profile over default, empty string counts as absent. Env keys: `TAP_BOOT_WEB__BRANDING__NAME`, `TAP_BOOT_WEB__BRANDING__GLYPH_PLUGIN`, `TAP_BOOT_WEB__BRANDING__GLYPH_PATH`. Provenance is recorded in the boot record.
- Read settings-free by `tap_web/boot.py`, the same reader as the landing pair, and tolerant of a bad file. The header does not fold it into settings: `tap_web/branding.py` re-resolves it per request (cached on the profile's and glyph's mtimes and the three env values), so a profile edit shows on the next page load with no restart.
- **Verify, fail soft.** After population, boot checks that the glyph resolves to an existing `.svg` file in that plugin's static directory and passes the safety check in `req-web-chrome-branding-glyph`. A missing plugin, missing file, wrong type or unsafe content is a **warning** naming the plugin and path, and the instance renders its text name. This is the opposite of the landing pair on purpose: a wrong landing page sends users to the wrong place, while a missing logo is cosmetic and must not block a boot.

#### Development

The name moves into the profile so that a product's identity is written down in the record that defines the product, beside its plugins, rather than in an environment variable set per container. The env var stays as the override because containers are configured that way.

**Name precedence (ruled by George 2026-10-20, relayed by rampart-pg):** `TAP_BOOT_WEB__BRANDING__NAME`, then the profile, then the existing `TAP_PRODUCT_NAME` environment variable, then `TAP`. A deployment that sets only `TAP_PRODUCT_NAME` and ships a profile name will now see the profile name; record the order in `spec-tap-settings.md`.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-web-branding-1 | Schema Documents The Block | Implemented | `boot.schema.json` declares `web.branding` with `name` and `glyph` (`plugin`, `path`), each described, no unknown keys, `glyph.plugin` and `glyph.path` required together. | |
| req-boot-web-branding-2 | Name In The Profile | Implemented | `web.branding.name` sets the instance's display name; with no glyph it is the text shown in the header. | |
| req-boot-web-branding-3 | Glyph Is A Plugin Pointer | Implemented | `glyph` is a plugin slug plus a path relative to that plugin's static directory; URLs, absolute paths and `..` are rejected at schema or load time. | |
| req-boot-web-branding-4 | Env Overrides Profile | Implemented | The three `TAP_BOOT_WEB__BRANDING__*` variables win over the profile values with provenance `env`; the empty string counts as absent. | `req-boot-variable-resolution`. |
| req-boot-web-branding-5 | Settings-Free Reader | Implemented | `tap_web/boot.py` reads the block with no Django import and returns an empty result, with a warning, on a bad file. | Same boundary as the landing pair. |
| req-boot-web-branding-6 | Unusable Glyph Warns, Never Aborts | Implemented | A glyph whose plugin or file is missing, is not `.svg`, or fails the safety check logs a warning naming plugin and path, and the instance renders the text name and default favicon. The boot completes. | Fail-soft by ruling (George, 2026-10-20); contrast `req-boot-web-section-4`. |
| req-boot-web-branding-7 | Name Precedence Recorded | Implemented | The name resolves in the order `TAP_BOOT_WEB__BRANDING__NAME`, profile `web.branding.name`, `TAP_PRODUCT_NAME`, `TAP`, and that order is written in `spec-tap-settings.md`. | Ruled 2026-10-20. |
| req-boot-web-branding-8 | Shipped Record Declares It | Proposed | The RAMPART profile declares its name and rampart glyph; profiles with no product identity declare none. | Asset supplied by George. |

#### Future

A named brand object bundling name, glyph, favicon and visual tokens (`req-web-chrome-branding-5`) would supersede this block.

### AI Section

RID: `req-boot-ai-section`

Status: `Implemented`

The profile's top-level `ai` section is `tap_ai`'s, the way `web` is `tap_web`'s: the bootloader's schema asserts its shape and documents each field; the owning app reads it. v0 carries the agent tool bounds of `req-tap-ai-bounds` (`tap_ai/specs/spec-tap-ai-v0.md`):

```json
"ai": {
  "bounds": {"requests_per_window": 60, "window_seconds": 60, "concurrent_calls": 4, "statement_timeout_ms": 30000}
}
```

Owner ruling 2026-12-07, verbatim: "the right way to do it is in the boot profile, let's do that and do it right. we've got a mechanism here where it can be read in boot profile, or environment variable, or flag or default, let's follow that pattern."

#### Implementation

- **Schema.** `tap_boot/schemas/boot.schema.json` declares `ai` (object, no unknown keys, an optional free-text `description`) and `ai.bounds` (object, no unknown keys) with the four names, each a positive integer and described. The retired `rows_per_result` and `bytes_per_response` (owner ruling 2026-12-07, Q21) are unknown keys. A profile that omits the section stays valid.
- **Read settings-free.** `tap_ai/boot.py` reads the section from `boot/<profile>.boot.json` with no Django import, tolerant of a bad file (it returns nothing and warns; the boot's schema validation is the strict guard), the boundary `tap_web/boot.py` and `tap_auth/boot.py` keep. `tap/settings.py` folds the result in at import from the active profile (`TAP_BOOT_PROFILE`): `TAP_AI_BOUNDS` holds the bounds that are set (`None` when none is) and `TAP_AI_BOUNDS_SOURCE` the provenance of each of the four. Provenance sits beside the mapping rather than inside it, unlike `TAP_WEB_LANDING`, because `TAP_AI_BOUNDS` is the name-to-integer mapping `tap_ai.bounds.configured()` validates.
- **The ladder, key by key.** Each bound is a boot variable (`req-boot-variable-resolution`): the environment over the profile. A flag is refused for it, because the running server reads it (`req-boot-variable-resolution-6`). The nested block is flattened the way `web.branding` is, so the env names are `TAP_BOOT_AI__BOUNDS__REQUESTS_PER_WINDOW`, `__WINDOW_SECONDS`, `__CONCURRENT_CALLS` and `__STATEMENT_TIMEOUT_MS`; an empty or blank value counts as absent.
- **The last rung is absent.** A bound neither the environment nor the profile sets is unset, with provenance `default` and no value: `req-tap-ai-bounds-1` stands, and `tap_ai.bounds.missing()` names it, so `manage.py api_route on mcp` stays refused.
- **A bad value stays visible.** An environment value is a string: it is coerced to an integer when it reads as one and otherwise kept as written, and a profile value is kept as written, so `tap_ai.bounds.configured()` refuses a bad one loudly. A key in the profile block that is not one of the four is carried through for the same refusal. The reader drops nothing.
- **Recorded.** After the auth phase, the boot records each bound that is set as a variable of section `ai` (key `bounds__<name>`) with its provenance (`req-boot-variable-resolution-3`, `req-boot-obs-record-3`). It verifies nothing at boot: `configured()` is the one validator.
- **Which records declare values.** Only `boot/core_dev_agent.boot.json`, with the owner's dev values (60, 60, 4, 30000; owner ruling 2026-12-07, mcp Q20c and Q20d: "dev profile only for now"). `core`, `core_dev`, `core_ci`, `soak`, `operator_sso`, `codespace_demo` and every deployment record declare none.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-ai-section-1 | Schema Documents The Bounds | Implemented | `boot.schema.json` declares `ai` and `ai.bounds` with no unknown keys, the four names each a described positive integer; a retired bound name, a non-positive or non-integer value and an unknown key are refused at profile load; a profile without the section loads. | Owner ruling 2026-12-07. |
| req-boot-ai-section-2 | Read Settings-Free | Implemented | `tap_ai/boot.py` reads the section from `boot/<profile>.boot.json` with no Django import and returns nothing, with a warning, on a missing or bad file. | Same boundary as `tap_web/boot.py`. |
| req-boot-ai-section-3 | Env Overrides Profile | Implemented | `TAP_BOOT_AI__BOUNDS__<NAME>` set in the environment wins over the profile value with provenance `env`, coerced to an integer; a profile value alone has provenance `profile`; an empty or blank value counts as absent. | `req-boot-variable-resolution`. |
| req-boot-ai-section-4 | Absent Is Unset, Bad Is Loud | Implemented | A bound set by neither is absent from `TAP_AI_BOUNDS` with provenance `default`, and `tap_ai.bounds.missing()` names it; a value that is not a positive integer, or a key that is not one of the four, reaches `TAP_AI_BOUNDS` and `configured()` refuses it. | `req-tap-ai-bounds-1`. |
| req-boot-ai-section-5 | In The Boot Record | Implemented | Each bound that is set is in the boot record as section `ai`, key `bounds__<name>`, with its value and provenance; an unset bound is not. | `req-boot-variable-resolution-3`. |
| req-boot-ai-section-6 | Dev Agent Record Only | Implemented | `boot/core_dev_agent.boot.json` declares `ai.bounds` with 60, 60, 4 and 30000; no other committed record declares an `ai` section. | Owner ruling 2026-12-07, mcp Q20c/d. |


### Minimal Core Baseline
----
RID: `req-boot-minimal-baseline`

Status: `Proposed`

The canonical baseline is **minimal, not maximal.** The old `base` profile installed *every* plugin, which quietly served two unrelated roles: the product/dev baseline (what a fresh instance *is*) and the test-everything vehicle (the one container the FULL test lane boots so a single pytest run can import every plugin). Conflating them is why `base` grew into a kitchen sink. Installing everything does not scale as plugins proliferate, and becomes **literally unwritable** once plugins live in their own repos/dists (the core repo cannot enumerate them) — so `base` is a monorepo artifact that must not survive the plugin refactor.

The replacement model:

- **`core` (`boot/core.boot.json`) — the baseline.** Zero plugins: the core `tap_*` apps only (grid + auth + web + api + cares + boot + health), a bare grid with only the core-owned types (`entity`, `edge`, `batch`, `keystone`, `dimension`, `search`), reaching out to nothing. What a real deployment starts from and *adds to*: the product baseline (a plain spawn boots `core_dev`, below). Minimal attack surface (the reconciliation posture favours the smallest declared set). **Landed + live-verified:** a zero-plugin `core` boots healthy, reconciliation `0 == 0`.
- **`core_dev` (`boot/core_dev.boot.json`) — the core test tier.** `core` + the fixtures the core suites run against: `grid_fixtures` (the neutral `grid_fixtures__*` vocabulary they build fixtures from), `gryphon_playground` (the Gryphon scenario corpus) and `validation_sample` (the in-tree sample plugin). Install-only: the one seed is `grid_fixtures`' run configuration for the cold-boot canary, and nothing is seeded from the other two. **Landed**; the last two were added 2026-12-07 so pre-boot reinstalls them on every start (tap#1753). Only `grid_fixtures` is the *baseline vocabulary* a plugin workspace is given (`req-dev-workspace-spawn-9`).
- **Every other profile is additive.** `samsite` = `core` + its plugin set. A **plugin's standalone-test profile is plugin-owned**. Its location has **moved into the package**: `spec-tap-boot-bootstrap.md` (`req-boot-bootstrap-records-in-package`) supersedes the old plugin-root `plugins/<slug>/<slug>.boot.json` location with in-package boot **records** at `tap_plugin/<slug>/boot/<name>.boot.json` — because a root-level file does not ship in the wheel and so cannot be fetched from an index/wheelhouse, whereas an in-package record rides the artifact and is source-type-agnostic. They boot via a bootstrap pointer (`spawn --from <source-ref>#<record>`), and a plugin may ship several (instance flavors). First instance: `gryphon_playground`'s `boot/playground.boot.json` + `boot/soak.boot.json` (`core` floor + `grid_fixtures` + `gryphon_playground`).

Test tiering is the corollary: the FULL lane's "one container, everything imported" model is the *only* thing `base = everything` was really buying. Moving to a minimal baseline means the core suites run on `core_dev`, each plugin's suite runs on its own per-plugin profile, and the fleet-asserting tests that once ran on the union tier went with it (tap#638): each plugin and product repository now proves itself against core `main` in its own nightly, and `tap_plugins/tests/test_report.py` runs with the core suites against whatever is installed — see `req-dev-validation-suite-tiers` and `req-dev-validation-product-line-lanes`.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-minimal-baseline-1 | Core Is Zero-Plugin | Implemented | `boot/core.boot.json` declares no plugins and boots healthy (reconciliation `0==0`, `TAP_PLUGINS` empty). | Live-verified via throwaway spawn. |
| req-boot-minimal-baseline-2 | Core-Dev Test Tier | Implemented | `boot/core_dev.boot.json` = `core` + the core-suite fixtures (`grid_fixtures`, `gryphon_playground`, `validation_sample`), install-only, with no seed beyond the cold-boot canary's run configuration; the profile the core suites boot against. | Same install set as `core_ci`, which also seeds. The two extra fixtures were added 2026-12-07: undeclared, every `uv sync` pruned a hand install of them (tap#1753). |
| req-boot-minimal-baseline-3 | Additive Profiles | Implemented | Every non-core profile is `core` + an explicit plugin set; no profile installs "everything". The one union there was (`test_all`, the test/gate superset) was retired with tap#638. | Landed 2026-07-03. `core`/`core_dev`/`core_ci` (repo-local) and the samsite record (in-package since 2026-08-09) all additive over the `core` floor. |
| req-boot-minimal-baseline-4 | Default Repoint | Implemented | The default spawn / entrypoint profile is repointed from `base` to `core_dev` (fast inner-loop: core + the core-suite fixtures). `core` is the explicit product baseline. | Landed 2026-07-03: `spawn-session.sh` `BOOT_PROFILE:-core_dev`, `docker/entrypoint.sh` `TAP_BOOT_PROFILE:-core_dev`. The promote gate explicitly boots `core_ci`, not the default. |

---

### Pre-Migrate Snapshot
----
RID: `req-boot-snapshot`  

Status: `Proposed`

As the last act of pre-boot — *before* `migrate` — the instance takes a full schema+data database snapshot, gated by a switch that **defaults to true**. This is the disaster-recovery primitive that makes forward-only migrations (`req-boot-idempotent`) safe.

#### Implementation

> **Plugin-refactor — not built in v0.** The first thing that will save a botched first-field-deployment database; also the foundation for a later periodic snapshot system.

- **Why before migrate, in pre-boot: the application has not started.** The DB is quiescent — no connections, no in-flight writes, no DDL contention — so the snapshot is fast, consistent, and uncontended, and it is a clean restore point for the *entire* standup, not just `migrate`.
- **Serial, always (at standup).** The snapshot completes and is verified before `migrate` mutates anything: the restore-point guarantee demands it, and `pg_dump`'s `ACCESS SHARE` would contend with `migrate`'s `ACCESS EXCLUSIVE` if they overlapped (the lock-queue cascade `req-boot-idempotent` avoids). Because the DB is quiescent, "serial" costs only the dump's own wall-clock. Big-DB latency is solved by snapshot *technology* — a copy-on-write volume snapshot (the upgrade path) — never by racing `migrate`.
- **Verify-before-proceed.** A backup that cannot be restored is a guarantee that is a latent lie until it fails; the snapshot is confirmed (completed, non-empty, restorable) before `migrate` runs. If the switch is on and the snapshot fails, abort loud (`req-boot-preboot`) — never `migrate` without the promised net.
- **Restore is a deliberate human action, never automatic.** The switch guarantees a restore *point exists* and records its location + provenance in the boot/install report; auto-restore-on-failure (masks the real problem, invites restore-loops) is explicitly rejected. Recovery from a bad/destructive migration or upgrade is *restore the snapshot*, not *reverse-migrate* (`req-boot-idempotent`). **Seeding** a new installation ([`req-tap-bake-initializer`](spec-tap-baked-instance.md#one-initializer-per-installation)) is not an exception to this rule: it restores nothing of the installation's own, only builds a new installation from a reviewed, pinned seed, and only into pristine stores.
- **v0 = `pg_dump`** (single portable artifact, MVCC-consistent, no app lock). **Volume/storage snapshot** (ZFS/LVM/cloud-volume; RDS-style pre-upgrade auto-snapshot) is the documented **scale upgrade path** — same light-now / heavy-later shape as the plugin DB-isolation path (`req-tap-plugin-type-db-affordance`).
- **Switch + dev-disable.** The switch is a boot-variable (`req-boot-variable-resolution`) in the `install`/pre-boot section, **default-true on absence** (safe-by-default: a new prod profile that forgets the field still snapshots; over-restriction relaxes cheaply, a forgotten snapshot retrofits expensively). Dev worktrees disable it via the env override (`spawn-session.sh` writes it into the session's `.env.local`), since dev DBs reset freely. **A skipped snapshot logs loud (WARNING)** — a disabled safety net must announce itself.
- **Foundation for periodic snapshots.** The snapshot is a small callable primitive in `tap/` (take → verify → name in report), so a future periodic/scheduled snapshot system is "call it on a schedule + add retention/rotation" — *don't build the scheduler now; just shape the primitive*. Periodic snapshots run against a **live** DB and are therefore **concurrent/online** (`pg_dump` is built for it: MVCC-consistent, `ACCESS SHARE` only) — the opposite concurrency answer from the quiescent standup case, for the same underlying reason (what else is touching the DB).
- **Security.** The artifact is sensitive-at-rest: inherit location/permission/retention discipline and record provenance. Lower-risk for TAP than most, since secrets live in `TAP_SECRETS_ROOT` files, not the DB — named, not implied.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-snapshot-1 | Snapshot Before Migrate | Implemented | `take_snapshot()` runs as the last pre-boot act, before `createcachetable`/`migrate`, while the app is not started (DB quiescent). | |
| req-boot-snapshot-2 | Switch Defaults True | Implemented | `snapshot_before_migrate` boot-variable, default true on absence; dev disables via `TAP_BOOT_INSTALL__SNAPSHOT_BEFORE_MIGRATE=false`; a skip logs WARNING. | |
| req-boot-snapshot-3 | Serial + Verify Before Proceed | Implemented | `pg_dump -Fc` then `pg_restore --list` verification (non-empty + restorable) before the entrypoint proceeds; failure with switch on raises. | |
| req-boot-snapshot-4 | Restore Is A Human Action | Implemented | The dump is written + its path logged; nothing auto-restores. | Seeding a new installation is not a restore ([`req-tap-bake-initializer`](spec-tap-baked-instance.md#one-initializer-per-installation)) |
| req-boot-snapshot-5 | pg_dump Now / Volume Upgrade Path | Implemented | Uses `pg_dump -Fc`; copy-on-write volume snapshot remains the documented scale upgrade path. | |
| req-boot-snapshot-6 | Callable Primitive | Implemented | `take_snapshot()` is a settings-free `tap/` primitive reusable by a future periodic system. | Periodic system itself is backlog |

---

### Schema From Models
----
RID: `req-boot-schema-from-models`  

Status: `Implemented`

A NEW database gets its schema straight from the models, not by replaying every migration. A new database needs the migrations' end state and none of their history, and replaying them from zero cost about twenty minutes once `aws_core` was installed, against seconds for creating the same tables from the models (tap#1258, measured in an aws_core stack: tap#1251). Every install takes the fast road by default since the 0.6.0 compatibility break (D3 of the break plan, PR# 1397 - tap), CI, dev stacks and every test database included; an install opts out to replay the migrations; and one CI lane keeps replaying the migrations from zero, on every change that could break them and on every release, and proves the two roads give the same database.

#### Implementation

- **One routine, four callers.** `tap_boot.model_schema` builds the schema the way Django's own `TEST.MIGRATE = False` does: `migrate --run-syncdb` with every app's migrations switched off for that call only, so every table is created from its model and the `post_migrate` handlers (content types, permissions, the default site, the spine natural-key catch-up) run over the real models. It then writes the `django_migrations` rows a migrate from zero would leave (a squashed migration records the migrations it replaces, as the executor does), directly rather than through `migrate --fake`, which renders the project state of every migration on its way and costs minutes with aws_core's graph. `manage.py migrate_from_models` is the command; the entrypoint, the cold-boot gate, `scripts/build-test-template` and the test harness all use the same routine.
- **Empty only.** "Empty" means no table but the DatabaseCache table (the entrypoint's `createcachetable` must run first, for the tap_health E001 check) and no applied migration. Any other database is migrated normally by the same command, because syncdb never alters an existing table and recording on top of it would mark a schema change done that never ran. So a restart, an upgrade, or a later plain `migrate` applies exactly the genuinely new migrations.
- **Nothing a model cannot carry is lost silently.** An audit (tap#1258) found no `RunSQL` in core, the plugins, Django, allauth or the other installed apps, no extension, trigger or view created by a migration, and 18 `RunPython` operations (14 in core and the plugins, 4 in Django and allauth), every one transforming rows that already exist, which on an empty database is none. The build therefore runs any `CreateExtension` (and subclass) a migration carries before it creates a table, and REFUSES, naming the migration, when a migration carries `RunSQL`: replaying raw SQL out of order is unsafe and dropping it would lose what it creates. A future `RunPython` that seeds rows is what the from-zero parity lane catches.
- **On for every install.** `install.schema_from_models` is a boot variable (`req-boot-variable-resolution`): env `TAP_BOOT_INSTALL__SCHEMA_FROM_MODELS` > the profile's `install.schema_from_models` > default **true**. Until the 0.6.0 compatibility break the default was false, so that a real install kept the road it already had (ruled before 0.5, when TAP promised no upgrade path); the break made the model build the road for every new database, because a from-models build is already the proven road in every CI lane and the from-zero parity lane proves it equals the migrations, so no install anywhere replays history (D3). `docker-compose.ci.yml` still defaults the env to true and `scripts/spawn-session.sh` still writes it true into a dev worktree's `.env.local`, so those stacks say what they do. The entrypoint resolves it once (`python -m tap.preboot --profile <id> --schema-from-models`, logged with its source) and runs `migrate_from_models` or `migrate`.
- **Tests.** `tap.test_settings` sets `TEST.MIGRATE = False` unless `TAP_TEST_MIGRATIONS=1`, and the test harness (`tap.pytest_harness`) wraps Django's `create_test_db` so every migration is recorded on the test database the moment it is created, outside any test's transaction and with `migrate` held at verbosity 0 (at 1 or above its "your models have changes" check costs minutes with migrations off), so the tests see the real migration graph fully applied (the plugin contract's applied-migrations check and the step-back migration tests keep working, which pytest-django's session-wide `--nomigrations` would break). `scripts/build-test-template` builds the clone source with `migrate_from_models`; a clone already carries the rows, and the clone's syncdb pass is a no-op.
- **One lane replays the migrations, on a trigger.** Nothing else runs them any more, so `core-ci.yml` carries a `from-zero` lane (tap#1420; until then `product-lines.yml`'s `migrations` job, nightly and on dispatch): it boots `core_ci` with the switch false (the entrypoint migrates from zero) and runs `python -m tap.schema_parity`, which builds one scratch database each way, in parallel, and compares the `pg_dump --schema-only` statements, the rows each road leaves per table (surrogate `id`s aside) and the recorded migrations. A difference, or a migration that no longer applies from zero, reds the caller. `product-lines.yml` runs the lane when `tap.ci_triggers` finds a from-zero trigger in the diff against `main`: a migration file (`migrations/<name>.py`, not `__init__.py`), a change of the Django version in `uv.lock` or of the `django` requirement in `pyproject.toml`, or the code that replays or builds a schema (`tap_boot/shallow_reload.py`, the `migrate` and `migrate_from_models` commands, `tap_boot/model_schema.py`, `tap/schema_parity.py`); a diff it cannot measure triggers it. It does not run nightly: since D3 every install builds a new database from the models, so the replay proves only what a trigger can change. `publish-release-tags.yml` runs it on every release.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-schema-from-models-1 | Empty Database Built From Models | Implemented | On an empty database (no table but the cache table, no applied migration) `manage.py migrate_from_models` creates every table from the models with migrations switched off, runs the `post_migrate` handlers, and records exactly the `django_migrations` rows a migrate from zero records; a later plain `migrate` then has nothing to apply. | `tap_boot/model_schema.py`; `tap_boot/tests/test_model_schema.py`. |
| req-boot-schema-from-models-2 | Boot Variable, Default On, Falls Through To Migrate | Implemented | `install.schema_from_models` resolves env > profile > default true; when true the entrypoint (after the schema preflight, `req-boot-schema-floor`, and `createcachetable`) and the cold-boot gate run `migrate_from_models`, which on a database that already holds a schema is exactly `migrate`; when false they run `migrate`. | `docker/entrypoint.sh`; `tap/preboot.py` `resolve_schema_from_models`; `tap_boot/management/commands/cold_boot_gate.py`. |
| req-boot-schema-from-models-3 | Nothing Lost Silently | Implemented | Before creating any table the build runs every `CreateExtension` a migration in the graph carries; a `RunSQL` anywhere in the graph (inside `SeparateDatabaseAndState` too) refuses the build, naming the migration, before the database is touched. | |
| req-boot-schema-from-models-4 | Test Databases From Models | Implemented | The pytest test database and the `tap_test_template` clone source are built from the models in core CI, plugin CI and local runs, with every migration recorded as applied; `TAP_TEST_MIGRATIONS=1` replays the real migrations instead. | `tap/test_settings.py`; `tap/pytest_harness.py`; `scripts/build-test-template`. |
| req-boot-schema-from-models-5 | Migrations Replayed On A Trigger, Parity Proved | Implemented | A lane (`core-ci.yml` `from-zero`) boots `core_ci` with the switch false and runs `tap.schema_parity`, which fails on any difference between a migrated and a model-built database in schema, rows or recorded migrations (accepting only a named difference's exact delta), and on a build that fails. `product-lines.yml` runs it on every event whose diff against `main` fires a from-zero trigger (`tap.ci_triggers`: a migration file, the Django version in `uv.lock` or `pyproject.toml`, or the schema-building code), or that cannot be measured, and `gate` fails its skip exactly there; `publish-release-tags.yml` runs it on every release, before the version is promoted. | `.github/workflows/core-ci.yml` `from-zero`; `.github/workflows/product-lines.yml` `from-zero`; `tap/ci_triggers.py`; `tap/schema_parity.py`; `tap/tests/test_schema_parity.py`, `tap/tests/test_ci_triggers.py`. Covers core and the `core_ci` fixture plugins. Not nightly since tap#1420: the reset release's D3 made every install model-built, so the nightly runs the upgrade lane (`req-boot-upgrade-parity-7`) instead. A plugin's own migrations are replayed by its repository's nightly, `plugin-nightly.yml`'s `from-zero` row ([`req-tap-plugin-extdev-repo-ci-17`](../tap_plugins/specs/spec-tap-plugin-external-development.md), tap#1262). |
| req-boot-schema-from-models-6 | On Everywhere By Default | Implemented | `docker-compose.ci.yml` defaults `TAP_BOOT_INSTALL__SCHEMA_FROM_MODELS` to true; `scripts/spawn-session.sh` writes it true into `.env.local`; `docker-compose.yml` passes it through empty, so an install that sets neither takes the default, true, and builds an empty database from the models. | Was "On In CI And Dev, Off In Real Installs" until the 0.6.0 compatibility break (D3). Seeding is its own opt-in, by a pinned seed in the deploy config ([`req-tap-bake-attest`](spec-tap-baked-instance.md#attested-artifacts)); this switch seeds nothing |

---

### Schema Floor Preflight
----
RID: `req-boot-schema-floor`  

Status: `In Development`

TAP supports databases from its compatibility floor forward (`COMPAT_FLOOR` in `tap/compat_floor.py`, 0.6.0, the reset release). At the floor every TAP-owned app's migration chain starts again at one `0001_baseline`, generated from the models. A database migrated before the reset records the old names, and every core app already has a `0001_initial`, so a plain `migrate` would read the old rows as applied history and either run nothing or run the baseline over tables that exist. Such a database is refused by name before the boot chooses a road, and reloaded; it is not upgraded. No production database existed when the floor was set, so a reload loses nothing real.

#### Status Details
In Development. The preflight is built (`tap_boot/schema_floor.py`, `manage.py check_schema_floor`) and wired into the entrypoint and the cold-boot gate, tested against stand-in migration rows and files, and against a real model-built database now that the reset has generated the baselines (`req-boot-reset-baselines`): that database records one `0001_baseline` for every TAP-owned app and passes, and the same database made to record `tap_grid` `0001_initial` instead is refused. Observed by hand on the candidate (2026-11-28): a database built by `origin/main`'s migrations is refused with the floor message. In Development until R (v0.6.0) is cut.

#### Implementation

- **One preflight, two callers.** `tap_boot.schema_floor.check_schema_floor` is the one check. The entrypoint runs it as `manage.py check_schema_floor` under the installation lock, before `createcachetable` and before it resolves `install.schema_from_models`; the cold-boot gate's `schema:migrate` step calls it before anything else. Both run it before `migrate_from_models`, because that command migrates any non-empty database normally (`req-boot-schema-from-models-2`). It reads `django_migrations` and writes nothing; a database with no migration table records nothing and passes.
- **TAP-owned apps only.** It covers core's apps, each a package directly at the root of the core repository, and every installed plugin's apps, each under the `tap_plugin` namespace the pre-boot conformance gate holds a plugin to (`req-tap-plugin-arch-identity-3`). Django's apps (`auth`, `contenttypes` and the rest), allauth and every other third-party app keep their own migration names and are never checked.
- **Per app.** An app with no recorded row is a fresh install of that app, such as a plugin added to a database already at the floor, and migrates normally. An app whose rows include a member of its baseline lineage migrates normally. The lineage is `0001_baseline` and every migration on disk whose `replaces` names a member of it, so a later squash that keeps its `replaces` (D5 of the break plan) still counts. An app whose rows include none of its lineage is refused.
- **Refusal versus crash.** The preflight is the first `manage.py` call the entrypoint makes, so anything that stops Django loading, such as a plugin importing a name core no longer has, fails here first. Only exit 3 is the floor's refusal; any other status is reported as a preflight that never reached a verdict, with its status (`req-boot-schema-floor-7`). Before this, every failure read "the database predates the compatibility floor", including a plugin `ImportError` on a brand-new database (2026-12-02, administrivia v0.3.0 on tap main).
- **The refusal** names each refused app with what it records, the floor, `0001_baseline`, and the reload: drop the database and boot again, which builds it from the models at the floor, then re-seed (a session stack: `scripts/dc down -v && scripts/dc up -d`, which destroys its data).
- **The grid data floor (0.10.0).** Owner ruling 2026-12-29: 0.10 breaks older grids rather than carrying their data across ("i'm willing to break pre-existing grids on this ... document it, come up with the dumbest possible solution and move forward"). The same preflight, after the floor check, refuses a database that records `tap_grid` migrations but not `0005_grid_data_floor`, the first migration of the 0.10 line, which changes nothing. Such a database holds grid data an older release wrote. The refusal says upgrading to 0.10 is a breaking change, names `GRID_DATA_FLOOR` and the latest `tap_grid` migration recorded, says nothing was migrated or written, and sends the operator to back the data up and follow `docs/upgrading-to-0.10.md`. It exits 3, as the floor's refusal does. A database recording no `tap_grid` migration is fresh and passes: it records the marker on its first migrate, built from the models or migrated. So an empty 0.9 install whose migrations are recorded is refused too, and its cure is the same reset. `GRID_DATA_FLOOR` is declared beside `COMPAT_FLOOR` in `tap/compat_floor.py` and is a floor of its own, because 0.10 resets no migration chain and so leaves plugins' `requires_tap` floor at 0.6.0. It is judged by a migration recorded before anything migrates, not by a batch's model version, because migrate raises the catalog's version before boot runs. Core's `migrate` command runs the same preflight before it migrates anything, so a migrate run by hand on an older grid is refused the same way rather than recording the marker that every later boot would accept (review of PR# 2166 - tap, round 5).
- **A database newer than the code** is still refused at start by the spine version check (`tap_grid.spine_version.refuse_newer_database`, `req-grid-entity-spine-version` rule 2), which the preflight leaves as it is.
- **Why a new name.** The baseline is not called `0001_initial`: that name is already recorded on every pre-reset database, so reusing it would make an old database look like one at the floor.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-schema-floor-1 | Pre-Floor History Refused | In Development | A database recording migrations of a covered app, none of them `0001_baseline` or a migration whose `replaces` reaches it, is refused before any road runs; one recording the baseline, or only a squash of it, passes. | `tap_boot/tests/test_schema_floor.py`: stand-in rows and files; this suite's own model-built test database, which records every app's `0001_baseline` and passes; and the same database recording `tap_grid` `0001_initial`, which is refused |
| req-boot-schema-floor-2 | A Fresh App Migrates | In Development | A covered app with no recorded row (a new database, or a plugin added to one at the floor) is not refused. | |
| req-boot-schema-floor-3 | TAP-Owned Apps Only | In Development | Core's apps and the `tap_plugin` namespace are covered; `auth`, `contenttypes`, allauth's apps and other third-party apps are never checked, whatever they record. | |
| req-boot-schema-floor-4 | The Refusal Says What To Do | In Development | The refusal names the app and what it records, `COMPAT_FLOOR`, `0001_baseline` and the reload command. | |
| req-boot-schema-floor-6 | Code From Before The Floor Refused | In Development | A covered app that carries migrations on disk, none of them `0001_baseline` or a migration whose `replaces` reaches it, is refused before any road runs, whatever the database records, so a plugin that declares the floor but was never reset fails before it writes; the refusal names the app, what it carries, `COMPAT_FLOOR` and `0001_baseline`. An app with no migrations on disk passes. | `tap_boot/tests/test_schema_floor.py` |
| req-boot-schema-floor-5 | Before The Road Is Chosen | In Development | The entrypoint runs `manage.py check_schema_floor` before `createcachetable`, before it resolves `install.schema_from_models` and before `migrate_from_models` or `migrate`; the cold-boot gate's `schema:migrate` step runs the same check first and caches, resolves and builds nothing on a refused database. | `tap/tests/test_schema_from_models_wiring.py`; `tap_boot/tests/test_schema_floor.py` |
| req-boot-schema-floor-7 | A Refusal Is Told Apart From A Crash | In Development | `manage.py check_schema_floor` exits 3 (`REFUSED_EXIT_CODE`) only when the floor refuses (`-1`, `-6`). The entrypoint reports exit 3 as the floor's refusal of the database or a plugin's migrations, and any other non-zero status as a preflight that failed before reaching a verdict, naming the status: an import error while Django loads a plugin, or an unreachable database, is never reported as an old database. | `tap_boot/tests/test_schema_floor.py` (the command's status); `tap/tests/test_schema_from_models_wiring.py` (runs the entrypoint's block under bash for statuses 0, 1, 2 and 3) |
| req-boot-schema-floor-8 | Grid Data From Before 0.10 Refused | In Development | A database recording `tap_grid` migrations, at its baseline lineage, but not `0005_grid_data_floor` is refused by `manage.py check_schema_floor` with exit 3, before anything migrates. The message says upgrading to 0.10 is a breaking change, and names `GRID_DATA_FLOOR` (0.10.0), the latest `tap_grid` migration recorded and `docs/upgrading-to-0.10.md`. An empty 0.9 install with its migrations recorded is refused the same way. | Owner ruling 2026-12-29; Issue# 1173 - tap |
| req-boot-schema-floor-9 | A 0.10 Database Passes | In Development | A database recording no migration passes the preflight, and so does one recording `0005_grid_data_floor` with every baseline. The test database, built from the models, records the marker and passes. | Owner ruling 2026-12-29 |
| req-boot-schema-floor-10 | A Hand-Run Migrate Is Refused | In Development | `manage.py migrate` on a database that records `tap_grid` migrations but not `0005_grid_data_floor` exits 3 with the grid data floor's refusal, and the marker stays unrecorded. | Review of PR# 2166 - tap, round 5 |

---

### Migration Reset To One Baseline
----
RID: `req-boot-reset-baselines`  

Status: `In Development`

At the compatibility floor (`COMPAT_FLOOR`, 0.6.0) TAP's migration history starts again: every TAP-owned app's chain is deleted and one `0001_baseline` is generated from the models, with no `replaces` (the 0.6.0 break plan, D4). With no production database, nothing needs the old names, and the schema preflight (`req-boot-schema-floor`) refuses a database that records only them. Before a chain goes, every effect of it the models cannot carry is named with its fresh-install treatment (D13): the model build refuses `RunSQL` and skips `RunPython` (`req-boot-schema-from-models-3`), so an unnamed effect would be lost on every fresh install.

#### Implementation

- **One command, rerunnable.** `scripts/reset-baselines [--check]`, run inside the web container from the checkout's root, runs `manage.py reset_baselines` (`tap_boot/reset_baselines.py`). It loads core and the in-repository fixture plugins only (`tap_plugins/tests/fixtures/*` with a migrations package), each from the checkout, naming their AppConfigs in `TAP_PLUGINS`; a plugin installed from its own repository is refused, because its chain names core's pre-reset migrations. `--check` audits and changes nothing. A branch that merges more of the old chain is reset by running it again.
- **Which apps.** Every installed app the schema preflight covers whose migrations package is inside the repository: core's `tap_auth`, `tap_cares`, `tap_files`, `tap_grid`, `tap_viz` and `tap_web`, and the `validation_sample` fixture plugin. A plugin's own repository resets its chain in the fleet pass, each `0001_baseline` depending on the `0001_baseline` of each app it depends on.
- **Refused before anything is deleted.** The models and the chain must agree (`makemigrations --check` clean), or the baseline would capture a schema no migrated database has. Every `RunSQL` and `CreateExtension` in a chain is refused, since the baseline would have to carry it as an explicit operation, and so is every `RunPython` not named in `tap_boot.reset_baselines.AUDITED` with its treatment. The audit at the reset found no `RunSQL`, `CreateExtension`, trigger or view, and twelve `RunPython` operations: ten transform or delete rows that already exist (nothing on an empty database), the version restamps among them leaving an uncatalogued type to its first registration (`tap_grid.model_version.register_type`); and `tap_grid` `0010`'s recipe fingerprints, which the `post_migrate` hook `tap_grid.spine_natural_key.sync_after_migrate` records on both roads. The spine-copy triggers, the spine version row and the natural-key catch-up were already `post_migrate` hooks and run on both roads.
- **Generated together.** The chains are deleted and `makemigrations --name baseline` runs once for every app, so each generated dependency on another reset app names its `0001_baseline`. Django's check of the connected database's recorded history is switched off for those two calls only: the reset is about files, and the database it is connected to is the kind it leaves behind.
- **Checked after.** Every app has `0001_baseline`, no migration declares `replaces`, every dependency on a reset app is on disk, and `makemigrations --check` is clean.
- **Not here.** The plugin repositories' resets (the fleet pass), the reload of every session stack, and the upgrade probe (`tap_boot/tests/upgrade_probe`), whose three hand-written variants rename their first migration to `0001_baseline` by hand.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-reset-baselines-1 | One Baseline Per App, Both Roads Equal | In Development | After the reset every in-repository TAP app's migration chain starts at `0001_baseline`, the baseline carries no operation the models cannot describe, and no migration declares `replaces`; later ordinary migrations follow it so a database at the compatibility floor upgrades by `migrate`. A database built from the models records the baseline and every later migration for every TAP-owned app and passes the schema preflight; a plain `migrate` from zero builds the same schema, rows and recorded migrations (`tap.schema_parity`). | `tap_boot/tests/test_schema_floor.py`; `tap.schema_parity` run by hand on the candidate. |
| req-boot-reset-baselines-2 | Nothing The Models Cannot Carry Is Lost | In Development | The reset refuses, before deleting anything, a chain whose models disagree with it, any `RunSQL` or `CreateExtension`, and any `RunPython` not classified in `AUDITED` with its fresh-install treatment. | `tap_boot/tests/test_reset_baselines.py` |
| req-boot-reset-baselines-3 | Rerunnable In One Command | In Development | `scripts/reset-baselines` loads only the in-repository plugins, refuses a run that loads an outside plugin with migrations, and a second run over the baselines regenerates the same files. | Observed on the candidate: the second run over the first run's baselines regenerated them unchanged but for Django's header date. |

---

### Shallow Reload For Migrate
----
RID: `req-boot-shallow-reload`  

Status: `Implemented`

A real `manage.py migrate` (an install that keeps the default, every upgrade of an existing instance, the plugin PR lane) replays migrations, and once `aws_core` is installed each plugin migration cost 25 to 35 s: Django re-renders, after every operation, the touched model, every model related to it and every model related to each of its foreign key targets (`ProjectState._find_reload_model`, even with `delay=True`). Every grid model points at `tap_grid.Entity` and every history model at `Entity` and the user model, so one operation re-rendered about 2,000 models although neither hub changes in a plugin migration (diagnosis and measurements: tap#1251). `req-boot-schema-from-models` removed the cost for empty databases that opt in; this removes most of it for every migrate, without rewriting any plugin's migrations.

#### Implementation

- **What is re-rendered.** `tap_boot.shallow_reload` re-renders the model the operation touched and every model that inherits from it. A model that refers to one of them keeps its class and has that relation repointed at the new class with Django's own wiring (`Field.do_related_class`), its auto-created many-to-many through tables with it. The state is marked delayed, so `RunPython` and `post_migrate` get a full fresh render, as they do after Django's own delayed reloads.
- **Where Django's reload runs instead, unchanged.** The touched model (or one inheriting from it) is `tap_grid.Entity` or the user model; what a referring model sees of it changed (its table, bases, `managed` or `proxy`, its primary key, or a field another model's `to_field` names: so an added, removed, altered or renamed primary key or referenced field, `AlterModelTable`); it is not rendered yet but a model state already refers to it; or a referring field's relation wiring is not Django's own. A `RenameModel` needs no rule: `ProjectState.rename_model` re-renders the renamed model's referrers with Django's `reload_models`, which is not replaced.
- **Scope.** `tap_boot` overrides the `migrate` command (`tap_boot/management/commands/migrate.py`) to run Django's command inside `shallow_reload.installed()`, which replaces `ProjectState.reload_model` and `MigrationExecutor._migrate_all_forwards` for the duration of that command only. Within it only the one state a forward plan advances takes the shallow road: each operation's `from_state` (a clone), `sqlmigrate`'s state and a backwards plan keep Django's reload. Before the forward plan the state is rendered fresh unless every class in it already belongs to its registry.
- **The objection on record.** tap#1253 was closed for replacing a private Django method, and this replaces two. What differs: the gain is about thirteenfold (tap#1275), the patch lives only inside one command with an off switch, and both roads are compared on every nightly; the upstream fix (Django #29898) has been open since 2018.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-shallow-reload-1 | Touched Model Only, Referrers Repointed | Implemented | On the shallow road an operation re-renders exactly the touched model and the models that inherit from it; every rendered relation that pointed at a replaced class points at its replacement afterwards, and the state is delayed. | `tap_boot/shallow_reload.py`; `tap_boot/tests/test_shallow_reload.py`. |
| req-boot-shallow-reload-2 | Django's Reload Wherever The Narrow Case Fails | Implemented | A hub, a changed table, bases, `managed`/`proxy`, primary key or referenced field, a not-yet-rendered model some model state already refers to, or a non-Django relation wiring makes the reload Django's own; a `RenameModel`'s referrers are re-rendered by Django's `reload_models`. | |
| req-boot-shallow-reload-3 | Forward Plan Of Migrate Only, Off Switch | Implemented | Only the state a `migrate` forward plan advances is on the shallow road; clones, other commands and backwards plans keep Django's reload; `TAP_MIGRATE_SHALLOW_RELOAD=0` makes `migrate` Django's command unchanged. | |
| req-boot-shallow-reload-4 | Same SQL, Same Models | Implemented | Replaying the installed migration graph both ways yields the same schema-editor SQL, migration by migration, and the same rendered models. | `tap_boot/tests/test_shallow_reload.py` replays core's graph (every app that is not a plugin); plugins are covered by `req-boot-shallow-reload-5`. |
| req-boot-shallow-reload-5 | Parity On A Trigger | Implemented | `tap.schema_parity` builds a third database with the shallow road, the migrated road with it off, and fails on any difference between those two in schema, rows or recorded migrations, as it does between the migrated and the model-built roads. | `.github/workflows/core-ci.yml` `from-zero` (on a from-zero trigger and every release, `req-boot-schema-from-models-5`); populated databases: `req-boot-upgrade-parity-5`. |
| req-boot-shallow-reload-6 | Django Drift Fails A Test | Implemented | A test pins the source of every Django function this rests on, so a Django upgrade that changes one fails until someone re-reads it. | `tap_boot/tests/test_shallow_reload.py`. |

---

### Upgrade Parity
----
RID: `req-boot-upgrade-parity`  

Status: `Implemented`

From the reset release R (v0.6.0) TAP supports upgrading a real, populated database, and CI must prove it (the 0.6.0 compatibility-break plan, D6, tap#1397). The from-zero roads of `req-boot-schema-from-models` and `req-boot-shallow-reload` compare EMPTY databases, and their row digest skips the surrogate `id` and every timestamp, which is right for two independent builds and wrong for an upgrade: an upgrade rewrites the same rows in place, so nothing about them, timestamps included, may change unless a migration says it does. This adds an upgraded road to `tap.schema_parity`, beside the from-zero roads and without changing them.

#### Implementation

- **The road.** `python -m tap.schema_parity --upgraded` makes a populated SOURCE database, reads what it holds, clones it twice (`CREATE DATABASE … TEMPLATE`, so the two inputs are identical), and runs `manage.py migrate` on one clone with Django's reload (`TAP_MIGRATE_SHALLOW_RELOAD=0`) and on the other with the shallow one, while a fresh head is built from the models. Exit 0 on parity, 1 on a difference (printed), 2 when a build fails, as the from-zero roads.
- **Two checks, kept apart.** *Schema:* the upgraded database's `pg_dump --schema-only` statements equal the fresh head's, compared as the from-zero roads compare a migrated with a model-built database (column order, generated names and `KNOWN_DIFFERENCES` aside), and both record the same migrations. *Meaning:* every row the source held is in the upgraded database, keyed by its primary key, with every column equal, the surrogate `id` and every timestamp INCLUDED (`meaning`, `compare_meaning`). A lost row, a dropped table or column, a changed value or a lost `django_migrations` row fails; so does an added row, except in `ROWS_ADDED_BY_POST_MIGRATE` (the content types and permissions `post_migrate` creates for a model a migration adds), and rows in a table a migration created are named as rows the model build cannot carry (the plan's D13). `MEANING_UNREAD` names the two tables not compared row by row, each with its reason: `django_migrations` (compared as a set) and the database cache. Then `manage.py upgrade_fixture verify` reads the fixture back under the head models.
- **Declared transforms.** A migration that deliberately rewrites stored values declares it on its class, `tap_transforms = (Transform(table=…, columns=(…,), reason=…),)` (`tap/migration_transforms.py`). Only those columns of that table are left out of both meaning checks, and only on an upgrade that applies that migration (`manage.py migration_transforms` lists the declarations; the harness keeps the ones among the newly recorded migrations). A declaration is a tuple of `Transform`s naming a table, a non-empty tuple of columns and a reason, or the reader fails naming the migration; declaring a column the source does not have fails the check. A column the migration adds needs no declaration (it had no value to keep; the schema check covers its shape). A migration cannot declare a table, or a row it adds or removes: under the plan's compatibility promise (D14) those are compatibility breaks, or need this requirement amended.
- **Declared drops (owner ruling 2026-12-02, Q121a).** A migration may drop a column that holds data if it declares the drop in the same tuple, as `Drop(table=…, columns=(…,), reason=…)`. The harness then checks that the source had the column and the upgraded database does not, notes the drop, and compares nothing else of it. An undeclared drop still fails (`<column dropped>` in the meaning report), a declared drop the upgrade did not make fails, and a `Transform` cannot cover a column the upgrade dropped (the report says to declare a `Drop`). A declared drop loses data an earlier release stored, which D14 promises to keep, so it is a ruling, not a convenience: the reason names it, and the spec that owns the table and the PR that carries the drop say what an upgraded install no longer has, so an operator or agent who finds the data gone can find why. Ruled while no production install ran the 0.6 line, so the first one is the run report's (below).
- **The first declared drop: `CollectionJob.summary` and `.results` (tap#1447, PR# 1459 - tap).** `tap_cares` `0004_run_report` drops both columns, on the job table and its history table. The run report replaces them, and a run that closed before the report keeps its status and gains a conclusion derived from it, but its old one-line summary and its error, warn and info lists are not carried into the report, which stays empty for such a run (Q112e). An install upgraded from v0.6.3 or earlier therefore loses those values. Anyone who needs them reads them before upgrading.
- **Row rewrites live in a migration of their own** (`req-boot-upgrade-parity-9`). On PostgreSQL, a migration that adds or alters indexed columns AND rewrites rows fails on a populated database with `cannot CREATE INDEX "<table>" because it has pending trigger events`: the row updates queue trigger events, and Django builds the migration's indexes at its end, inside the same transaction. An empty database, which every test suite uses, never shows it; only the upgrade lane does. The cure is Django's own advice: put the `RunPython` (or `RunSQL`) in its own migration after the schema one. `tap_cares` `0002`/`0003` and `0004`/`0005` were split for exactly this (PR# 1459 - tap).
- **The populated fixture** (`tap_boot/upgrade_fixture.py`, `manage.py upgrade_fixture write|verify`) is written only through TAP's own surfaces, never raw SQL or a direct ORM write: auth sync, the dimension vocabulary and the `validation_sample` fixture plugin's seed as the bootloader, the way boot writes them (after reconciling the collector and emitter nodes, as boot does before any seed); then the fixture's GRIFT documents (`tap_boot/upgrade_fixtures/v<N>/`, fixed ids, imported in name order) and service-layer patches and tombstones as the collector actor, which holds `grid.delete`. Version 1 holds: stable identities (fixed entity ids) and references (edges among fixture nodes and into the plugin seed, dimension keys that reference Dimension nodes); live and tombstoned nodes and edges; history (a GRIFT re-observation and two service patches; every entity's history count equals its version, `req-grid-history-version`); FLIP maps naming the batches that wrote each field; dimension values, one changed by re-observation; and plugin data (the `validation_sample` model, edge type and seed). `verify` checks each entity's type, liveness, version, history count and latest history row, fields, FLIP batches, endpoints and dimension value, leaving out a field whose column an applied migration declares it transforms.
- **Versioned.** `FIXTURE_VERSION` names the documents and the expectations; the fixture's batches record it in their `source` (`tap_boot.upgrade_fixture.v<N>`), and `verify` checks a database against the version it holds. `--mint-fixture DIR` builds a source from the current code, writes the fixture and dumps it (`pg_dump -Fc`) beside a manifest (fixture version, the tap version from `pyproject.toml`, the recorded migrations, the dump's sha256); `--upgraded --source-dump DIR` restores such a dump, refusing one whose digest does not match, as the source. A later fixture version adds documents and an expectations entry; an older one stays while a release that minted it is supported.
- **Pre-R mode.** Until R exists there is no older release, so without `--source-dump` the source is the current code's own model-built database and `--upgraded` applies nothing. Its test (`tap/tests/test_schema_parity_upgraded.py`) runs the road against a representative later migration instead: the upgrade probe (`tap_boot/tests/upgrade_probe`, installed only through its own settings module, its variant chosen by `TAP_UPGRADE_PROBE`) is at `0001` in the source and gains a `0002` at head that adds a column and rewrites a declared fixture column; its `corrupt` variant is the same migration with one undeclared write (it re-stamps the rewritten nodes' spine `updated_at`), which the meaning check must fail on.
- **Version 2: the run records** (`FIXTURE_VERSION = 2`; version 1's entities are its first part). Through the configuration, arming, schedule and run services, as a `tap_admin` operator made by the op boot's auth phase uses for the first admin (`tap_auth.sync.ensure_initial_admin`): a configuration of the fixture plugin's no-op emitter (fixed id) is created, edited, armed (`armed_history_id`, a revision pin, `req-tap-cares-runconfig-model-3`) and edited again; one schedule targets it and one targets the collector's seeded configuration; a collection run and a dry emission run execute in-process (the immediate task backend), each pinning the configuration revision it ran with. `verify` checks, on top of version 1's, the configuration's revisions in order and its history count, that the arming pin still resolves to the revision it armed, each schedule's live `SCHEDULED_TARGET`, and that each run is finished and its pinned history row still exists. A plugin other than the in-repo fixture is not written.
- **In CI** (tap#1420, the plan's step 8). No baseline database is kept anywhere, so `core-ci.yml`'s `upgrade` lane mints one each run. `.github/actions/ci-release-images` resolves the supported release, as the caller declares it: `latest-release` (GitHub's latest release) or `previous-release` (the newest `vX.Y.Z` tag behind the ref's first parent, for the release gate, which gates an untagged commit and reads its predecessor from that commit's own history, `req-boot-release-tagged-last-4`), stepping over any release listed as never published (`req-boot-upgrade-parity-10`); only a whole-string `vX.Y.Z` is used, and its commit is read from the forge. It pulls that release's `tap-web` and `tap-db` by index digest once their SLSA provenance verifies as `publish-images.yml` on `main` at exactly that commit, and fails with the reason when either is unpublished or does not verify, with no fallback. The release's own tree is checked out beside head and booted on its own `docker-compose.yml` with those two images (`core_ci`, model-built as a real install of it is); the release's own `--mint-fixture` writes and dumps the fixture; the release stack, its volumes and its tree are removed; head boots `core_ci` and runs `--upgraded --source-dump` over the dump. The release's database reaches head as that dump, not as a data volume under a swapped image, because the road clones its source on head's database server. `product-lines.yml` runs the lane nightly, on dispatch, and on any diff that fires an upgrade trigger (every from-zero trigger, `req-boot-schema-from-models-5`, and the fixture's code: `tap_boot/upgrade_fixture.py`, `tap_boot/upgrade_fixtures/`, `tap/migration_transforms.py` and their two commands); `publish-release-tags.yml` runs it from the previous release on every release. Plugin CI's upgrade road does the same over a pinned product composition ([`req-tap-plugin-extdev-repo-ci-19`](../tap_plugins/specs/spec-tap-plugin-external-development.md)).
- **Across the grid data floor (owner ruling 2026-12-29).** A release whose data predates the grid data floor (`req-boot-schema-floor`, 0.10.0) is not upgraded, so it is not checked for parity. When the `--source-dump` fixture records no `tap_grid.0005_grid_data_floor`, `--upgraded` instead restores it and runs head's `manage.py check_schema_floor` on it, and passes only on exit 3 with the 0.10 refusal and the upgrade note named. The log says it did so. The switch is keyed to the marker the fixture records, as the preflight is, not to its version string, so a development head that already records the marker runs parity. From the first release that records the marker (0.10.0) the lane checks parity again with no change (`req-boot-schema-floor-8`).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-upgrade-parity-1 | Upgraded Schema Equals A Fresh Head | Implemented | `tap.schema_parity --upgraded` upgrades a populated source with `manage.py migrate` and fails on any difference between its schema and a fresh model-built head's (compared as `req-boot-schema-from-models-5` compares, with only its named differences accepted) or in the migrations the two record. | `tap/schema_parity.py` `upgraded`; `tap/tests/test_schema_parity_upgraded.py`. |
| req-boot-upgrade-parity-2 | Every Source Row Kept, Timestamps Included | Implemented | Every row of every table the source held (but the named `MEANING_UNREAD` tables) is in the upgraded database under the same primary key with every column equal, ids and timestamps included, outside the declared transforms; a lost row, table, column or recorded migration, a changed value, or an added row outside the named `post_migrate` tables fails, and so does the fixture's `verify` under the head models. The named tables are those in which a `post_migrate` handler registers a model a migration adds: Django's content types and permissions, and `tap_grid`'s type version, natural-key recipe and spine table rows; a changed or lost row in any of them still fails. | `meaning`, `compare_meaning`, `ROWS_ADDED_BY_POST_MIGRATE`; `tap_boot/upgrade_fixture.py` `verify`. |
| req-boot-upgrade-parity-3 | Only Declared Columns Are Exempt | Implemented | A migration declares the columns it rewrites as `tap_transforms`, a tuple of `tap.migration_transforms.Transform` (table, non-empty column tuple, reason); only those columns of that table, and only on an upgrade that applies the migration, are left out of the meaning checks. A malformed declaration fails naming the migration; a declared column the source lacks fails the check. | `tap/migration_transforms.py`; `manage.py migration_transforms`. |
| req-boot-upgrade-parity-4 | Versioned Fixture Written Through The Services | Implemented | The populated fixture is written through auth sync, GRIFT import and service-layer writes only, as named program actors and, from version 2, a `tap_admin` operator made by boot's first-admin op; version 2 adds a configuration with history and an arming revision pin, schedules targeting configurations, a collection run and an emission run, and `verify` checks the pins still resolve; its version is recorded in its batches' `source`; `--mint-fixture` dumps it with a manifest carrying the fixture version, the tap version and the dump's sha256, and `--source-dump` replays it, refusing a dump that does not match. | `tap_boot/upgrade_fixture.py`; `tap_boot/upgrade_fixtures/`; `manage.py upgrade_fixture`. |
| req-boot-upgrade-parity-5 | Stock Versus Shallow On A Populated Upgrade | Implemented | The same populated source, cloned, is upgraded with Django's reload and with the shallow one; any difference between the two in schema (statement for statement), recorded migrations or any row fails, apart from the named `WRITE_TIME_COLUMNS`, which record when a `post_migrate` handler wrote a row and so differ between any two runs. Rows of Django's content type and permission tables (`NAMED_BY`) are matched by what they name (app label and model; content type and codename), not by surrogate id: when a migration adds more than one model the two reloads create those rows in a different order. | Extends `req-boot-shallow-reload-5` from empty to populated databases. |
| req-boot-upgrade-parity-6 | Pre-R: A Representative Migration, And A Corrupting One That Fails | Implemented | Until R exists, the test upgrades a source built from the current models through a synthetic `0002` that adds a column and rewrites a declared fixture column, and passes; the same migration with one undeclared write fails the meaning check (exit 1, naming the column). | `tap_boot/tests/upgrade_probe`; `tap/tests/test_schema_parity_upgraded.py`. |
| req-boot-upgrade-parity-7 | The Supported Release Upgrades In CI | Implemented | `core-ci.yml`'s `upgrade` lane mints the populated fixture with the supported release's own code on that release's provenance-verified `tap-web` and `tap-db` images (resolved as the caller declares, `latest-release` or `previous-release`, `vX.Y.Z` only), then boots head and runs `tap.schema_parity --upgraded --source-dump` over the dump; an unpublished or unverifiable release image fails the lane with the reason, except a release listed as never published, which the lookup steps over (`req-boot-upgrade-parity-10`). Provenance is checked against every attestation on the digest (counted, then recounted only while a miss coincides with a strictly growing count), not the CLI's default newest 30. `product-lines.yml` runs it on `schedule`, on `workflow_dispatch` and on any diff that fires an upgrade trigger (`tap.ci_triggers`), and `gate` fails its skip on any of those; `publish-release-tags.yml` runs it from the previous release before the version is promoted. | tap#1420, the plan's step 8 and finding 4 (no job upgraded from an older release, and the release gate never migrated). `.github/workflows/core-ci.yml` `upgrade`; `.github/actions/ci-release-images`; `tap/tests/test_schema_from_models_wiring.py`, `tap/tests/test_ci_shared_actions.py`. A lane only proves itself in CI: the first run is this change's own PR when its trigger fires, else the first nightly. |
| req-boot-upgrade-parity-8 | A Declared Drop Is Checked | Implemented | A migration declares a column it drops while it holds data as a `tap.migration_transforms.Drop` (table, non-empty column tuple, reason) in `tap_transforms`. On an upgrade that applies it, the source must have the column and the upgraded database must not, and the drop is noted rather than failed; a declared drop the upgrade did not make, or of a column the source lacks, fails, and a `Transform` of a column the upgrade dropped fails naming `Drop`. An undeclared drop still fails (`req-boot-upgrade-parity-2`). | Owner ruling 2026-12-02 (Q121a), made while no production install ran the 0.6 line. First use: `tap_cares` `0004_run_report` drops `summary` and `results` (tap#1447). `tap/migration_transforms.py` `Drop`, `dropped_columns`; `tap/schema_parity.py` `compare_meaning`. |
| req-boot-upgrade-parity-10 | A Release Never Published Is Stepped Over By Name | Implemented | `.github/actions/ci-release-images/never-published` lists, one per line, each `vX.Y.Z` release that was tagged but whose images can never be published, with the issue recording why (`owner/repo#n`, required). When the release a lookup would choose is listed, `latest-release` takes the newest unlisted published release, and `previous-release` the newest unlisted tag in `HEAD^`'s history, strictly older than the listed one by version (not API order or ancestry). Each listed tag the lookup actually met (a published release, or a tag in `HEAD^`'s history) and stepped over is named, and is stepped over only while the registry answers exactly "not found" for that reference of each of `tap-web`, `tap-db` and `tap-nginx`; an image that exists fails the lookup (the entry is wrong), as does any other answer. A listed tag the lookup never met is neither probed nor named. Every `latest-release` caller sees the skip, so the nightly scan then scans the newest release that has images. An unlisted release is never skipped, so one with missing images still fails the pull by name. A missing list, one that is not a regular file, a malformed entry (including one without exactly one issue), or a list that leaves no older release fails the lookup. | v0.6.5's images failed the release CVE gate at its tagged commit and a rebuild reproduced it, and v0.6.6's release run upgrades from v0.6.5, so neither can publish (tap#1636). A tag's release run uses that tag's own workflows, so the list takes effect from the next release (v0.6.7) and at once for every PR. `tap/tests/test_ci_shared_actions.py`. |
| req-boot-upgrade-parity-9 | Row Rewrites In A Migration Of Their Own | Implemented | No in-repository migration after `0001_baseline` mixes `RunPython` or `RunSQL` with schema operations, so a populated PostgreSQL database never hits `cannot CREATE INDEX … because it has pending trigger events` on upgrade. | Found by the upgrade lane on PR# 1459 - tap (`tap_cares` `0002`, now split into `0002`/`0003` and `0004`/`0005`). `tap_boot/tests/test_reset_baselines.py`. |

---

### Releases Are Tagged Last
----
RID: `req-boot-release-tagged-last`  

Status: `Implemented`

A tap release's git tag and GitHub release are created only after its release gate has passed everything: the four core_ci lanes (line, cold-boot, from-zero, and the upgrade from the previous release), the Trivy CVE gate, the attestation gate and the retag of every image (tap#1683; ruled by George 2026-12-05, Q100 and Q103). Until then the org-bots release-please run tagged the release-please merge within the hour and the tag push started the gate, so a version whose gate failed was left tagged and released with no images: v0.6.5 (a fixable CVE) and v0.6.6 (its upgrade lane), both stepped over since by name (`req-boot-upgrade-parity-10`). A consumer reading GitHub's latest release, a boot record pinning the tag or `TAP_VERSION` naming it then met a version that could not be pulled.

#### Implementation

- **The merge starts the gate.** `publish-release-tags.yml` runs on a push to `main` that changes `.release-please-manifest.json`, at that commit's own copy of the workflow, one run per commit (`concurrency` keyed by the SHA, never cancelled). Its first job, `release-commit`, reads the version from the commit's manifest, which must name exactly the one package `.` at `X.Y.Z` or `X.Y.Z-rc.N` (a release or a release candidate of one, `req-boot-release-tagged-last-6`), later than its first parent's (a move backwards would otherwise become GitHub's latest release, which every `latest-release` consumer follows; `scripts/release_candidate.py version`, whose only input is the commit's full SHA); the release PR, as exactly one merged PR into `main` whose merge commit is this commit, from a `release-please--` branch of this repository, labelled `autorelease: pending` (or `autorelease: tagged`, on a re-run); that no tag for that version (`vX.Y.Z` or `vX.Y.Z-rc.N`) names another commit; and the version's section of the commit's `CHANGELOG.md` as the release notes (`scripts/release_candidate.py notes`, the body release-please gave every release it published). Anything else fails there, before any lane runs. Every later job reads the commit and version from this job, never from a ref.
- **Then the gate, unchanged.** The four core_ci lanes run on that commit (`ref` is the resolved commit), `candidate` waits for its `:sha-<short>` manifests, `release-cve-scan` and `retag` gate and promote them as before (`req-cicd-base-image-lifecycle-2`, `req-cicd-sbom-4`, `req-dev-validation-product-line-lanes-11`).
- **Tagged last, by tap itself.** `publish-release` needs every gate job and is the one job in tap holding `contents: write` and `pull-requests: write`, with its own `GITHUB_TOKEN`; no App key lives in tap (Q103a). It runs no action, only `git ls-remote` and `gh api`. It first creates the version's tag (`vX.Y.Z`, or `vX.Y.Z-rc.N` for a release candidate) as its own ref at the gated commit (`POST git/refs`; a 422, the tag having appeared meanwhile, is read back the same way) and fails unless the tag reads back as that commit. Only then does it create the GitHub release on that tag, with `tag_name` and no `target_commitish` (a release POST that creates its tag ignores `target_commitish` for a tag that already exists, which is the race the ref-first order closes), `name` equal to the tag, the notes, and never a draft. A release is published with `prerelease=false` and `make_latest=true`, both set explicitly, since `latest-release`, the nightly scan and plugin-nightly read the newest version from GitHub's latest release; a release candidate is published with `prerelease=true` and `make_latest=false` and is never the latest (`req-boot-release-tagged-last-6`). It reads the tag back and fails unless it names the gated commit, then labels the release PR `autorelease: tagged` and removes `autorelease: pending`, which is how release-please learns the release is no longer owed. Before any write it re-reads the release PR's labels and fails unless the PR still carries `autorelease: pending` or `autorelease: tagged`, so a run that starts after a version was abandoned does not tag or publish it, even when an earlier attempt made the tag. A tag already naming the commit is left as it is. A release already present on the tag is left as it is only when it is what this job publishes: on that tag, not a draft, and a prerelease exactly when the commit is a release candidate; any other release found there fails the job before the release PR is marked tagged, so a candidate standing as an ordinary release is never reported as done. A re-run of a release that went through is therefore safe; a tag naming another commit fails the job before anything is written. A tag made with a `GITHUB_TOKEN` starts no workflow; nothing needs it to.
- **release-please does not tag tap.** `release-please-config.json` declares `"skip-github-release": true` at the top level. The pinned release-please CLI honours it itself (its `github-release` builds no release for a package that sets it, so `scripts/cut-release.sh` and `run-as-maintainer.sh` cannot tag tap either), and org-bots' release-please workflow reads the same key as the repository's explicit "tags itself" marker and skips its `github-release` step for it by name. `release-pr` is unaffected: it finds the last release from the GitHub release and tag this workflow made. While a merged release PR is still labelled `autorelease: pending`, release-please opens no next release PR.
- **A version whose gate fails is never tagged.** A failure outside the commit (a cancelled image build, a runner fault) is recovered by fixing that (for a missing image, dispatching `publish-images` with `ref` set to the commit) and re-running the failed jobs; nothing was tagged, so the re-run starts clean. A failure the commit itself carries (a fixable CVE in its images, a broken upgrade) cannot pass: the version is abandoned untagged, and its merged release PR keeps `autorelease: pending`, so release-please opens no next release PR. The fix lasts one release-please cycle (ruled 2026-12-05, Q111b): a maintainer takes `autorelease: pending` off the merged release PR, and sets the top-level `"bootstrap-sha"` in `release-please-config.json` to the failed release commit's full SHA through an ordinary PR. Finding no release or tag for the version its manifest names, release-please then collects only the commits after that commit for the next release (its `bootstrapSha` stop), instead of walking its whole commit search depth into one oversized changelog. Once that next release is tagged, the key is removed again. The failed version is never reused (no `release-as`): the next release is the version after it, and the failed one stays unpublished and untagged. No new `never-published` entry is needed for it, because neither lookup ever meets a tag that does not exist. One state is not untagged: a `publish-release` that made the tag and failed before publishing the release. The ruleset keeps that tag, so the version is tagged but unpublished. It is abandoned the same way (the label comes off, and no run started afterwards publishes it), but how release-please advances past a tag with no release is not yet verified; the abandon procedure must not be relied on for that state until it is (tap#1786). Each run uses `publish-release` as its release commit carries it, so a run started from a release commit older than the label re-read (tap#1782) lacks it: once such a version is abandoned, its failed jobs are not re-run.
- **The lookups need no tag of the candidate.** `previous-release` lists the tags in the history of the candidate's first parent and takes the newest exact `vX.Y.Z` among them by version, so it names the release before the candidate from history alone, and `latest-release` names the newest published release, whose images the release gate has already promoted. Neither depends on the candidate's tag, which does not exist while it is gated; and since a release now exists only with its images, the minutes between a release and its promotion, in which `latest-release` named a release with no images, are gone.
- **A release candidate is gated the same and published differently (tap#2202).** A manifest version is a release, `X.Y.Z`, or a release candidate of one, `X.Y.Z-rc.N` with N from 1 up; no other pre-release or build form is a version, and `release-commit` refuses a commit that names one before a lane runs. A release candidate sorts after every release before its `X.Y.Z` and every earlier candidate of it, and before `X.Y.Z` itself, so the manifest cannot move from a release to a candidate of that same release. `release-commit` reports the kind (`scripts/release_candidate.py kind`: `release` or `candidate`), and `publish-release` is the only job that reads it: a release candidate runs the same four lanes, the same CVE gate, the same attestation check and the same retag (its images are tagged `:X.Y.Z-rc.N`), and its `vX.Y.Z-rc.N` tag is created last, as a release's is. It is then published as a prerelease that is not the latest release (`prerelease=true`, `make_latest=false`, both set explicitly), because every reader of "the supported release" reads GitHub's latest (`latest-release`, the nightly scan, plugin-nightly) and a release candidate is not one. `publish-release` checks the kind against the whole tag and publishes nothing when they disagree. A release already on a candidate's tag that is not a prerelease, or is a draft, fails the job before the release PR is marked tagged. The organisation's tag ruleset names `refs/tags/v[0-9]*.[0-9]*.[0-9]*`, a pattern a candidate's tag also matches, so a `vX.Y.Z-rc.N` tag can be neither moved nor deleted, as a release's cannot. `previous-release` never answers with a release candidate's tag: the gate of the next candidate, and of the release itself, starts from the release before them. A plugin tests against a release candidate by declaring `requires_tap = ">=X.Y.Z-rc.N"`, spelled as the tag is, because plugin CI checks out `v` plus the floor as written (`req-tap-plugin-extdev-repo-ci-7`); that range also admits `X.Y.Z`, while `>=X.Y.Z` does not admit a candidate of it. `COMPAT_FLOOR` is a release and a candidate does not move it. Nothing here starts a release candidate: that is a `Release-As: X.Y.Z-rc.N` footer on a commit to `main`, which release-please turns into the release PR a maintainer merges.
- **The release PR is scanned.** On every update of the release-please PR, `product-lines.yml`'s `release-pr-cve` builds each of `tap-web`, `tap-db` and `tap-nginx` from the PR's merge ref (amd64, `TAP_FIPS=1`, publish-images' registry cache read-only, loaded locally, never pushed) and scans it as the release gate does: `trivy-image-scan` in `release-gate` mode (HIGH and CRITICAL with a fix, the checkout's `.trivyignore`) and `scripts/release_cve_gate.py`'s three verdicts, so a finding and a scan that did not happen both fail. `setup` names the release PR positively (`release_pr`: a `pull_request` from a `release-please--` branch of this repository), and `gate` requires the job's success there and accepts its skip only where `release_pr` is `false`. The release gate still scans the published images after the merge; this moves the same verdict to before it, where a red costs a fix instead of a version.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-release-tagged-last-1 | The Release Commit Starts The Gate | Implemented | `publish-release-tags.yml` runs on a push to `main` that changes `.release-please-manifest.json`, never on a tag, one uncancelled run per commit. `release-commit` resolves the version (the manifest names exactly `.` at `X.Y.Z` or `X.Y.Z-rc.N`, later than the first parent's), the one merged release-please PR whose merge commit it is, labelled `autorelease: pending` or `autorelease: tagged`, and the release notes, and refuses any other commit, or one whose version tag (`vX.Y.Z` or `vX.Y.Z-rc.N`) names another commit, before a lane runs; every lane gates the commit it resolved. | `scripts/release_candidate.py`; `tap/tests/test_release_tag_last.py`. |
| req-boot-release-tagged-last-2 | Tagged And Released Only After Every Gate | Implemented | `publish-release` needs `release-commit`, the four lanes, `candidate`, `release-cve-scan` and `retag`, is the only job in tap with `contents: write` or `pull-requests: write`, uses its own `GITHUB_TOKEN` and no action, first makes the version's tag (`vX.Y.Z` or `vX.Y.Z-rc.N`) as its own ref at the gated commit and reads it back, then publishes the release on that tag, a release as the latest (`prerelease=false`, `make_latest=true`) and a release candidate as `req-boot-release-tagged-last-6` says, reads the tag back again, then marks the release PR `autorelease: tagged` and removes `autorelease: pending`. Before tagging, it re-reads the release PR's labels and refuses, making and publishing nothing, unless the PR still carries `autorelease: pending` or `autorelease: tagged`: a run that starts after a version was abandoned under the Recovery procedure tags and publishes nothing, even when an earlier attempt made its tag (Recovery abandons a failed run, so no publisher of that version is still running). It creates nothing over a tag naming another commit, recreates nothing already in place, and marks nothing tagged unless the tag names the gated commit. | `tap/tests/test_release_tag_last.py` runs the job's body against stubs. |
| req-boot-release-tagged-last-3 | release-please Does Not Tag tap | Implemented | `release-please-config.json` declares `"skip-github-release": true` at its top level; the pinned release-please CLI then builds no release for tap, and org-bots' release-please workflow skips `github-release` for any repository declaring it. | The org-bots half lives in `unified-systems-com/org-bots` (`.github/workflows/release-please.yml`). |
| req-boot-release-tagged-last-4 | The Lookups Need No Tag Of The Candidate | Implemented | The release gate's upgrade lane resolves `previous-release` from the untagged release merge's first parent to the newest release behind it. | `tap/tests/test_ci_shared_actions.py`. |
| req-boot-release-tagged-last-5 | The Release PR Is Scanned Through `gate` | Implemented | On a `pull_request` from a `release-please--` branch of this repository, `release-pr-cve` builds `tap-web`, `tap-db` and `tap-nginx` from the PR's tree, loads them without pushing, and scans each with the release gate's mode, waivers and classifier; `gate` fails unless it succeeded there, and accepts its skip only where `setup` said `release_pr=false`. | `tap/tests/test_release_tag_last.py`. The scan reads a locally built image, so it has no digest to verify (`tap/tests/test_ci_shared_actions.py` names it as the one such scan). |
| req-boot-release-tagged-last-6 | A Release Candidate Is Gated The Same And Never The Latest | Implemented | A manifest version is `X.Y.Z` or `X.Y.Z-rc.N` (N from 1 up) and nothing else; a candidate sorts below its release and above every earlier candidate of it. `release-commit` reports the kind, and only `publish-release` reads it: no job is skipped or chosen by it. A candidate is tagged `vX.Y.Z-rc.N` last and published with `prerelease=true` and `make_latest=false`; a kind that does not match its whole tag publishes nothing, and a release already on the tag with other flags marks nothing tagged. `previous-release` steps over candidate tags, in the gate of a later candidate and of the release itself. | `scripts/release_candidate.py`; `tap/tests/test_release_tag_last.py`; `tap/tests/test_ci_shared_actions.py`. |

---

### Boot Variable Resolution
----
RID: `req-boot-variable-resolution`  

Status: `Implemented`

A boot-profile value may be overridden at runtime through a standard precedence ladder, so per-environment overrides (e.g. disabling the snapshot in dev) are a *general mechanism*, not a bespoke flag per setting.

#### Implementation

> **Built in two steps.** The environment and record layers came first, with the plugin refactor (the snapshot switch was the first key). The flag layer and the one settings table followed on 2026-12-13 (tap#1910); they are described after the convention below.

- **Precedence (highest wins): CLI flag > environment variable > boot-profile value > built-in default.** This is the near-universal config-resolution standard (Viper/Cobra, built for 12-factor apps): a default in the profile, a deployment override via env, a single-run override via flag.
- **Env naming — systematic, not ad hoc.** Map a profile key to an env name by: prefix `TAP_BOOT_`, uppercase, nested sections joined by `__` (double-underscore — bash-safe on every platform, unlike `:`/`.`; the convention Spring Boot / pydantic-settings / typed-settings converge on). Example: `install.snapshot_before_migrate` → `TAP_BOOT_INSTALL__SNAPSHOT_BEFORE_MIGRATE`. This fits TAP's existing env convention (`TAP_GRID_ID`, `TAP_SECRETS_ROOT`, `TAP_PLUGINS`, `TAP_PLUGIN_CONFIG`). The snapshot switch is then one key under this scheme, not a one-off `TAP_SKIP_DB_SNAPSHOT`.
- **Resolve-once + provenance (protects config-as-code, `req-boot-trust`).** The resolver produces one effective value per key and records the **effective value and its source** (flag/env/profile/default) in the boot/install report. An override is therefore never a *silent* divergence from the declared profile — it is a loud, audited line ("snapshot: false — source: env"). Viper's own rule applies: the resolved configuration, with provenance, is the single source of truth.
- **Pre-Django constraint.** The snapshot key is read by the settings-free pre-boot wrapper, so the resolver is a settings-free helper in `tap/` (env + CLI + JSON + default; no Django settings framework). It is shared by the pre-boot wrapper (pre-Django) and `manage.py boot` (post-Django).
- **Scope — don't build Viper.** Adopt the precedence + naming + report-the-effective-value as the standing convention so every future boot variable inherits it. The environment and record layers were wired first (env is what dev-disable needs); the flag layer followed (tap#1910, below).

**The flag layer and the one settings table (built 2026-12-13, tap#1910).** Owner ruling 2026-12-13 (Q88), verbatim: "88 a generic, b i refuse, c leav and record, d keep, e yes". The questions it answers are quoted with each rule below.

- **One table.** `tap/boot_settings.py` lists every scalar setting on the ladder: its section and key, what reads it (the pre-boot stage, the boot, or the running server), and the values it may take. It is standard library only, so the pre-boot stage imports it. `resolve_var` is the one function that resolves a setting, and its top rung is the flags the running command put in force.
- **One generic flag (Q88a, "generic").** `--set <section>.<key>=<value>`, repeatable, on `manage.py boot` and on `python -m tap.preboot`. The key is the ladder's key, and the record's own dotted path is accepted (`ai.bounds.window_seconds` is `bounds__window_seconds`; `web.branding.glyph.plugin` is `branding__glyph_plugin`). A value a flag supplied is recorded with source `flag`. A flag lasts one command.
- **A flag reaches only the process it is given to (Q88b, "i refuse").** So a flag is accepted only by the command that reads the setting. A flag for a setting the running server reads (`web.landing_*`, `web.branding__*`, `ai.bounds__*`, `api.routes`, `auth.agent_oauth__*`) is refused by both commands, with a message naming the environment variable and the record field that set it (`api.routes` is read only by the boot as built, and stays refused by Q107b); a flag for a pre-boot setting given to `manage.py boot`, or the reverse, is refused naming the other command. A key the table does not list, a flag with no value, a value the setting does not take (a boolean flag takes `true/1/yes/on` or `false/0/no/off` and nothing else) and one setting given twice with different values are refused too. Every refusal happens before the command runs anything: no write, and nothing in the boot record. `auth.agent_oauth`'s four settings are in the table as server-read since tap#1909 put them on the ladder (`-9`), so a flag for one is refused with its environment variable named.
- **The two named flags.** `--profile` and `--collections` keep their names and are the flag layer of two settings in the table, resolved by `resolve_var` like the rest; `--set` is refused for them, so each has one spelling. `--profile` is over `TAP_BOOT_PROFILE`, on `manage.py boot` and now on `python -m tap.preboot` too (the flag is no longer required there when the variable is set). `--collections` is over `TAP_BOOT_POPULATION__COLLECTIONS`, new here; a value there that is not `run`, `defer` or `only` is refused. Neither has a record layer: one selects the record, the other describes how this launch is split, not the installation. The boot record carries both with their source (`variables`, `boot.profile` and `population.collections`).
- **`population.on_failure`** is on the ladder: a flag over `TAP_BOOT_POPULATION__ON_FAILURE` over the record's value, resolved once before any phase and recorded with its source. A value that is not `abort` or `continue` aborts the boot before any write.
- **Modes are not settings.** `--check` and `--allow-empty` on `manage.py boot`, and `--schema-from-models` on `python -m tap.preboot` (which prints the resolved value and exits), say what one run does. They have no environment or record layer and are not in the table. No run takes a flag it would drop: `--check` refuses every `--set`; `--schema-from-models` refuses every `--set` but its own setting's, and that setting's flag is refused on a pre-boot run without it, because only the query reads it; a boot with no record named (`--allow-empty`) refuses every `--set`, because it has no population. `--check` makes the same `population.on_failure` resolution the boot makes first, so a value the boot would refuse fails the check too.
- **Named exceptions.** Each is deliberate; none is a pattern to copy.
  - *Built-in values (Q88d, "keep").* `install.snapshot_before_migrate`, `install.schema_from_models` and `population.collector_preflight` are `true` when no layer sets them: each is a safety net that is on unless someone turns it off, and turning it off is logged with its source. Two more are kept the same way (Q107a, owner ruling 2026-12-13, verbatim: "107 - follow your recommendations"; the recommendation was to keep both): `population.on_failure` is `abort`, the safe value, and `--collections` is `run`, the unsplit boot, when no layer says. These five are the ruled exceptions to "a setting no layer sets leaves the decision unmade" (`req-boot-record-operator`).
  - *Required, with no default.* `install.offline` has no built-in value, and the record must declare it even when a flag or the environment gives the value for one launch, so its source is never `default` ([`spec-tap-boot-offline.md`](spec-tap-boot-offline.md) `req-boot-offline-declared`, Q341b). Pre-boot reads it, so its flag is `python -m tap.preboot --set install.offline=`, and pre-boot hands the resolved value and its source to the boot, which records them in the run record (`req-boot-offline-recorded`).
  - *One environment name.* `TAP_BOOT_PROFILE` predates the `TAP_BOOT_<SECTION>__<KEY>` rule and is kept; every deployment sets it. It is the only name the table overrides.
  - *Three whole-list variables (Q88c, "leav and record").* `TAP_AUTH_PROVIDERS`, `TAP_AUTH_INITIAL_ADMINS` and `TAP_AUTH_INITIAL_GRANTS` each carry a JSON list that replaces the record's `auth` value wholesale. They do not follow the naming rule, are not on the ladder and take no flag: the ladder resolves scalars, and these are lists of objects.
  - *A one-way override.* `TAP_FIPS_SYSTEM_GATE` can only force the FIPS scan on; it cannot turn off what the record turns on. It stays off the ladder.
  - *Host and deployment variables (Q88e, "yes": out of scope).* `TAP_INSTALLATION_DIR`, `TAP_SECRETS_ROOT`, `TAP_BASE_URL` and the like describe the host, not what the record declares. They are environment only.
- **Known and not changed here.** `tap/settings.py` reads the server's `web` and `ai` sections from the record `TAP_BOOT_PROFILE` names. A `manage.py boot --profile` that names a different record applies that one while the server's settings keep reading the environment's; the boot logs a warning and goes on. Whether to refuse it is tap#1925 (Q107c). An environment boolean is no longer read leniently: a boolean that pre-boot or the boot resolves on the ladder refuses a word that is neither true nor false, from any layer, and aborts the stage that reads it (`req-boot-offline-bool-values`). The server's own reads already refused one: `auth.agent_oauth`'s `enabled` (`-9`), because a typo there must not silently decide whether an authorization server runs, and `web.django_admin_enabled`, which leaves the admin off and names the value.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-variable-resolution-1 | Precedence Ladder | Implemented | `resolve_var()`: flag > env > profile > default. A flag in force wins over the environment and the record and is returned with source `flag`; out of force, the same call reads the environment again. | |
| req-boot-variable-resolution-2 | Systematic Env Mapping | Implemented | `env_var_name()` maps `TAP_BOOT_<SECTION>__<KEY>`; one name that predates the rule is kept, `TAP_BOOT_PROFILE`, and no other setting has a name of its own. Empty-env-as-absent guarded. | |
| req-boot-variable-resolution-3 | Resolve-Once + Provenance | Implemented | `ResolvedVar(value, source)` returns one effective value + its provenance; logged at pre-boot. Full boot-report surface is `req-boot-report` (deferred). | |
| req-boot-variable-resolution-4 | Settings-Free Resolver | Implemented | `resolve_var()` is a settings-free `tap/` helper usable pre-Django, and the same function is what `manage.py boot` and the `web`, `ai`, `api` and `auth.agent_oauth` readers call after Django starts. | |
| req-boot-variable-resolution-5 | Generic Flag | Implemented | `--set <section>.<key>=<value>`, repeatable, on `manage.py boot` and `python -m tap.preboot` sets a setting that command reads, over the environment and the record, for that one command. A malformed flag, an unknown key, a missing value, a value the setting does not take, and one setting given twice with different values are each refused. No run accepts a flag it would drop: `--check` and a boot with no record refuse every `--set`, `--schema-from-models` refuses every one but its own setting's, and a pre-boot run without it refuses that one. | Q88a. |
| req-boot-variable-resolution-6 | A Flag Only Where It Is Read | Implemented | A flag for a setting the running server reads is refused by both commands with a message naming its environment variable; a flag for a setting the other command reads is refused naming that command. The refusal comes before the command runs anything: no boot record, no run. Every key a server-side reader resolves is in the table as server-read, and the refusal is the same whether the flag spells the ladder key or the record's path. | Q88b. |
| req-boot-variable-resolution-7 | Named Flags On The Ladder | Implemented | `--profile` (over `TAP_BOOT_PROFILE`) and `--collections` (over `TAP_BOOT_POPULATION__COLLECTIONS`) resolve through `resolve_var`; the boot record carries each with its source, also the record of a boot that stopped because the named record could not be loaded; a blank `--profile` is refused on both commands, never read as absent; a `collections` value in the environment that is not a mode is refused; `python -m tap.preboot` takes the record from the flag, then the environment, and stops when neither names one. | |
| req-boot-variable-resolution-8 | On-Failure On The Ladder | Implemented | `population.on_failure` resolves flag over `TAP_BOOT_POPULATION__ON_FAILURE` over the record, is recorded with its source, and a value that is not `abort` or `continue` aborts the boot before any phase and fails `--check`. | |
| req-boot-variable-resolution-9 | Agent Sign-In Settings On The Ladder | Implemented | `auth.agent_oauth`'s `enabled`, `access_token_lifetime_seconds`, `refresh_token_lifetime_seconds` and `signing_key_ref` each resolve the environment (`TAP_BOOT_AUTH__AGENT_OAUTH__<NAME>`) over the record, through one reader that settings and the boot both call; a flag is refused for them (`-6`). Nothing is defaulted: a server that is on with a lifetime or the key name unset by every layer stays off and the boot fails naming the setting and both places it can be set. A value the environment supplies that is not a true or false word, not a whole number of seconds of 1 or more, or not a secret's name is refused the same way whether the server is on or off, and is never read as on; only being stated at all depends on the server being on. A record's value of the wrong form is refused by the record's schema, as every record field is, and that message quotes the value as the record file already holds it. The boot record carries each setting some layer set, with its source, written before the check so a boot the check stops still has them; an environment value that was refused is recorded as unusable with its source and never as given, and no message of this reader repeats it, because a key pasted into a variable where its name belongs must not be written anywhere. The key name the environment gives is a secrets consumer beside the record's own, also while the server is off, so turning the server off by the environment never makes a secrets entry stale; a name the record gives is a consumer while the record enables the server, as before, and also while the environment alone turns the server on, since it is then the key the server loads. A record that leaves the server off and names a key, with nothing turning it on, consumes nothing. A key name that was refused is reported as that, naming the setting and the layer that set it, before the secrets rules run, and a boot that stops there still records each setting's source. The secrets entry stays the record's. A record that itself says `enabled: true` still states both lifetimes and the key name (its schema), and the environment may override any of them. | tap#1909; Q86 d and e. |
| req-boot-variable-resolution-10 | Signing Key Field Renamed | Implemented | The signing key's name is `auth.agent_oauth.signing_key_ref`, and its environment name is `TAP_BOOT_AUTH__AGENT_OAUTH__SIGNING_KEY_REF`. The field used to be called `signing_key_secret`. It was renamed because scanners read any `*_secret` field holding a string as a hard-coded credential, even though this field only names a secret. A record whose `auth.agent_oauth` still has `signing_key_secret` is refused. So is a non-blank `TAP_BOOT_AUTH__AGENT_OAUTH__SIGNING_KEY_SECRET`; a blank one is unset, as everywhere on the ladder (`-2`). The message names the old field and the new one, and never repeats the value. The refusal applies with the server on or off. It is checked before the auth section's schema (the only schema that reads `auth.agent_oauth`'s fields; the record's own schema checks only that `auth` is an object) and before the secrets rules run, so the operator is told about the rename, not about an unexpected property or a stale secrets entry. There is no alias, and the old name is never read as the new one. Secret keys themselves (such as `agent-oauth`) keep their names. | tap#2030; owner ruling George Q215a and Q215b, 2026-12-17. |

---

### App-Registered Section Handlers
----
RID: `req-boot-sections`  

Status: `Proposed`

Each capability app owns its profile section through a registered handler. Apps cannot overwrite each other's sections.

#### Implementation

> **Deferred — not built in v0** (see [v0 Scope](#v0-scope-minimal-useful)). Kept `Proposed` as the planned shape; its first consumer is the authN Google OIDC provider configuration (`req-tap-auth-providers`), which will define the section + schema shape concretely. v0 implements the phases directly in the boot command (`req-boot-phases`); a phase's op-call becomes a handler body when this lands — an additive refactor, not a rewrite.

- A section handler bundles: a stable `section_key`, a **mandatory** JSON Schema fragment for that section's shape, and a `validate(section_data)` / `plan(section_data)` / `apply(section_data)` interface — not merely a schema plus `apply(dry_run=True)`. `validate` does **semantic pre-resolution** (resolve references, catch impossible config) before any mutation; `plan` reports what would change; `apply` mutates.
- Handlers register on a `tap_grid` `Registry` (`tap_grid/registry.py`), which **raises `ImproperlyConfigured` on a duplicate key** by default (no `merge_fn`). Two apps registering the same `section_key` is therefore a hard startup error — the immutability is structural, not convention.
- Registering a handler without a schema fragment is itself a registration error: every section is schema-described or it does not exist.
- The bootloader passes each handler **only its own section's data** — this isolates *configuration*: a handler cannot be driven by another section's config, so config-level cross-section coupling is structurally impossible. It is **not** a code sandbox: handler code is trusted Python and can technically query or mutate anything, exactly like all boot code (`req-boot-trust`). The guarantee is honest as **data isolation, not code isolation**.
- Section handlers and the registry live in `tap_boot` (not the domain apps): each handler calls the relevant capability app's boot-agnostic ops (`auth` → `tap_auth.sync_auth` + initial admin + provider config; `identity` → the `tap_grid` keystone service; `population` → the plugin GRIFT import path + `tap_cares` collector firing). This keeps the dependency direction one-way (`req-boot-app`).
- The registry is populated at app `ready()` time (read-only registration only, consistent with `req-tap-plugin-load-v0-ready-readonly`); the handlers' `apply` runs only under the explicit boot command.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-sections-1 | Registered Handlers | Proposed | Sections are provided by app-registered handlers on a `tap_grid` registry. | |
| req-boot-sections-2 | Duplicate Section Fails | Proposed | Two handlers for one `section_key` raise `ImproperlyConfigured` at startup. | |
| req-boot-sections-3 | Schema Mandatory | Proposed | A handler without a JSON Schema fragment cannot register. | |
| req-boot-sections-4 | Section Data Isolation | Proposed | A handler receives only its own section's *data* (config isolation, no cross-section config coupling); handler *code* remains trusted, not sandboxed. | |

---

### Validate Before Apply
----
RID: `req-boot-validate`  

Status: `Proposed`

The whole profile is validated before any of it is applied.

#### Implementation

> **Deferred with `req-boot-sections` — not built in v0** (see [v0 Scope](#v0-scope-minimal-useful)). The two-layer framework lands with the section handlers it validates (first consumer: authN Google OIDC config). v0 keeps only the cheap guard that already exists in `fire_boot_collectors`: an unknown plugin/collector key fails loud before any population step (`req-boot-population`).

- Validation has **two layers, both before any mutation**:
  1. **Schema (shape):** every present section validates against its handler's JSON Schema fragment; unknown section keys and unknown fields fail loud (`additionalProperties: false` at the section level).
  2. **Semantic (pre-resolution):** each handler's `validate` resolves references before any `apply` runs — unknown plugin/collector keys, missing required secret references, unsupported profile version, and impossible/contradictory config (e.g. an auth config that would lock out every admin) are caught up front, not discovered mid-mutation. This generalizes `fire_boot_collectors`' existing "unknown key aborts before any collector fires." Schema alone catches shape, not these.
- A `--dry-run` / `plan` mode runs both validation layers and reports the planned actions (which sections, which population steps, in what order) **without mutating** state. It is the **best current plan, not a guarantee** — like Terraform's plan, state can drift between plan and apply, so a dry-run is advisory.
- Dry-run defaults to **offline / no outbound**: schema + semantic validation + local plan only. Live checks (provider reachability, OIDC discovery, upstream probes) are opt-in via an explicit `--live-checks`, never the default.
- Failures are loud and machine-readable: the error names the offending section/field/step so a zero-touch caller (or an AI operator) can correct the profile and re-run deterministically.
- Validation is independent of where the profile came from (boot-embedded today; a standalone source later, per the secondary non-boot config-source item in `spec-tap-auth-v0.md`'s Backlog) — the validator operates on the loaded document, not its origin.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-validate-1 | Validate All First | Proposed | All sections validate before any `apply` runs. | |
| req-boot-validate-2 | Unknown Rejected | Proposed | Unknown section keys / fields fail loud. | |
| req-boot-validate-3 | Dry Run Advisory + Offline | Proposed | `--dry-run`/`plan` validates and reports the best current plan (advisory, may drift) without mutating; defaults offline, live checks opt-in via `--live-checks`. | |
| req-boot-validate-4 | Loud Machine-Readable Failure | Proposed | Validation errors name the offending location precisely. | |
| req-boot-validate-5 | Semantic Pre-Resolution | Proposed | Beyond schema shape, handlers semantically validate (unknown plugin/collector/secret-ref, bad version, impossible config) before any `apply` mutates. | |

---

### Fixed Phase Order
----
RID: `req-boot-phases`  

Status: `Implemented`

Boot runs sections in a fixed, code-defined phase order. Profiles cannot reorder phases.

#### Implementation

> **v0 phase order: `posture → auth → grid_infra → population → web`** (see [v0 Scope](#v0-scope-minimal-useful)).
>
> Updated 2026-09-16. The order had been recorded as `auth → population` while the code had already grown `grid_infra` and `web`, and `posture` was added ahead of `auth` by tap#272 — the deploy security posture gate runs before any write, and its answer does not depend on the profile. Each addition is what this requirement's last bullet describes: a new phase added in code with explicit placement, never declared by a profile. Recorded here because a stated phase order that no longer matches the code is a declaration that reads as verified and is not. The fuller `bootstrap → identity → auth → population` described below is the future shape: v0 needs neither a separate `bootstrap` actor-resolve phase nor an `identity` keystone phase, because nothing writes through the service layer before `auth`. In v0 the boot actor is resolved *in* the `auth` phase (after `sync_auth` creates it) and bound (`acting_as`) for `population`.

- Coarse phase order is hardcoded, not config. **v0: `posture → auth → grid_infra → population → web`** (the fuller order below is added in code as those phases gain content).
- **`bootstrap` resolves the boot actor first.** Identity, auth, and population are all service-layer writes, and the auth doctrine forbids `User=None` at the service boundary (`req-tap-auth-actor-model`) — so a named actor must exist before the *first* boot write. The `bootstrap` pre-phase creates-or-resolves the `tap_bootloader` `program` built-in actor (`req-tap-auth-builtins`); every subsequent boot write runs as `tap_bootloader`. The chicken-and-egg of the *first* actor is resolved cleanly: creating it is a low-level bootstrap write *below* the named-actor contract — the same place the auth spec puts migrations / raw table creation — and once it exists, identity/auth/population all go through the service layer as a named actor. This supersedes any "identity is the first phase" reading: identity writes the keystone, which needs the actor, so it cannot be first.
- **Authority, scoped — not omnipotence.** Boot writes need *authorization*, and capabilities sync in the `auth` phase, so the bootloader actor must be able to write during `identity`. Rather than implicit boot-omnipotence, the `bootstrap` pre-phase grants `tap_bootloader` an **explicit, least-privilege, code-defined boot-capability bundle** — exactly what boot needs (`grid.write`, `grid.import_grift`, the auth/capability/provider-management capabilities, `config.manage`, `cares.run_collectors`) and no more. It deliberately **excludes destructive grid demolition boot never needs** — `grid.purge` (DEBUG-destructive) and `grid.delete` — so a boot *bug* cannot nuke the grid. Boot's own destructive operations (keystone overwrite, capability prune, user deactivation) live in the auth/config/capability domain, not arbitrary grid mutation, so the exclusion costs boot nothing.
  - This bounds the blast radius of boot *bugs* (anti-footgun, `req-boot-trust`); it is **not** a sandbox against a *malicious* profile. Because the bundle includes capability-management, a malicious trusted profile could self-escalate — accepted, since boot config is code-level-trusted by design. Least-privilege here protects against accidents and documents boot's reach: the right level of defense, not security theater.
  - The grant is established at `bootstrap` (resolve the actor + grant its scoped bundle) before `identity` — an explicit scoped grant, not a disabled gate. This supersedes the earlier "implicit boot privilege" framing and settles the authz chicken-and-egg cleanly.
- The load-bearing invariant remains **auth before population**: the remaining `program` built-in actors, capabilities, and grants land in the `auth` phase before `population` seeds or collects under them.
- Profiles control **what is in** each section and the **intra-population** step order (`req-boot-population`) — never the phase sequence itself.
- Phase order is intentionally rigid until there is a concrete reason to relax it; new phases are added in code with explicit placement, not declared by profiles.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-phases-1 | Fixed Order | Proposed | Phase order (`bootstrap → identity → auth → population`) is code-defined; profiles cannot reorder phases. | |
| req-boot-phases-2 | Auth Before Population | Proposed | Auth (capabilities, built-in actors, grants) is applied before any actor-attributed population work. | |
| req-boot-phases-3 | Bootstrap Actor First | Proposed | A `bootstrap` pre-phase resolves the `tap_bootloader` actor before identity; all boot writes run as it, so no boot write is `User=None`. | |
| req-boot-phases-4 | Least-Privilege Boot Actor | Proposed | `tap_bootloader` is granted an explicit least-privilege boot-capability bundle (no `grid.purge`/`grid.delete`), not full admin — bounding the blast radius of boot bugs. | |
| req-boot-phases-5 | Dimension Vocabulary Before Population | Implemented | Every boot, for every profile and for an auth-only (`--allow-empty`) standup, imports the dimension vocabulary as the first grid write after `grid_infra` and before any population step, through the GRIFT importer as the bootloader: core's (`tap_grid/data/dimensions.grift.json`: `tap.meta`, `tap.graph`, `tap.cares`) first, then each installed plugin's `[grift] dimension` bundle (`req-tap-plugin-manifest-v0-grift-11`) in INSTALLED_APPS order, whether or not the profile seeds that plugin, because names and knobs resolve from live Dimension rows (`req-grid-dimension-reference-9`). Each bundle's seed batch has a fixed id, so it imports once: a re-boot skips it and writes nothing, and the plugin's own seed-plugin step later skips it the same way. A bundle that cannot be read, holds anything but Dimension nodes, redeclares a Dimension id core declares (a move between plugins stays allowed; aws-build Q85a), or does not import aborts the boot, naming the bundle and each issue; later bundles do not run. Intrinsic to the orchestrator, not a profile step, so no profile can omit or reorder it. Ruled 2026-11-13 (aws-build Q63; extended to plugins by aws-build Q67c, unified-systems-com/tap#1188). | `tap_boot/orchestrator.py::_phase_core_vocabulary`; `tap_plugins/seeding.py::import_dimension_vocabulary` (`::seed_dimension_vocabulary`), the op `import_plugin_grift` also runs before a plugin's bundles (`req-tap-plugin-load-v0-upsert-7`, aws-build Q69b); `tap_boot/tests/test_orchestrator.py::TestCoreVocabulary`, `::TestPluginDimensionVocabulary`. |
| req-boot-phases-6 | Plugin Data Gate After Posture | Implemented | Every boot, for every profile and for an auth-only standup, runs a `plugin_data` phase directly after `posture` and before `auth`: the plugin data mount gate and the provisioning of every declared plugin data directory (`req-tap-plugin-datadir-mount-gate`, `req-tap-plugin-datadir-provision`). It needs no database. A refusal aborts the boot. | `tap_boot/orchestrator.py::_phase_plugin_data`; specified in `tap_plugins/specs/spec-tap-plugin-data-directory.md`. |
| req-boot-phases-7 | File Store Gate After Plugin Data | Implemented | Every boot, for every profile and for an auth-only standup, runs a `files` phase directly after `plugin_data`: the file store's mount gate, initialisation of an empty root, and recovery (`req-tap-files-mount-gate`, `req-tap-files-write`). It does nothing when the store is not enabled and needs no database. A refusal aborts the boot. | `tap_boot/orchestrator.py::_phase_files`; specified in `specs/spec-tap-file-store.md`. |
| req-boot-phases-8 | Spine Columns Before Auth | Implemented | Every boot, for every profile and for an auth-only standup, runs a `spine_columns` phase directly after `files` and before `auth`, the first phase that writes to the database: a registered typed table without the spine-copy columns aborts the boot, naming each table and the remedy (`req-grid-entity-spine-copies` rule 20). It reads the schema only, and passes on any database built from the models. | `tap_boot/orchestrator.py::_phase_spine_columns`, `tap_grid.spine_copies.assert_columns`; `tap_boot/tests/test_record.py` (phase order) and `tap_grid/tests/test_spine_copies.py` (the refusal). Q57b, Issue# 1284 - tap. |

---

### Population Phase
----
RID: `req-boot-population`  

Status: `Implemented`

The population phase brings plugins online and populates them, as an ordered list of declared, interleavable steps.

#### Implementation

> **v0:** built — it maps directly onto the existing standup ops (`import_plugin_grift` path + `reconcile_collector_nodes` + collector firing). With `req-boot-validate` deferred, the unknown-key pre-resolution below is v0's validate-before-mutate.

- The `population` section is an **ordered** list of steps; each step is one of the v1 step-types:
  - `seed-plugin`: bring a plugin online — its types/edges/searches are registered (already done at `ready()`), then its GRIFT seed bundles are imported via the `import_plugin_grift` path. **Convergence caveat:** GRIFT dedups by batch identity — re-importing an *identical* batch is skipped, so an *edited* bundle does **not** converge on re-boot unless its batch identity changes. Boot resolves this explicitly rather than assuming upsert: the default is **durable version-bumped batches** (a plugin bumps its batch version when content changes, so the new identity converges), with a **DEBUG-only boot force/reimport** mode for dev iteration; production never blind-force-reimports. This decision is named so it is chosen, not silently assumed — the trap is an edited-but-not-bumped bundle that silently skips while boot reports success.
  - `fire-collector`: fire a collector via `run_collection`, with the per-profile `on_failure` and sequential-ordering semantics absorbed from `spec-dev-boot-collectors.md`. Under run configurations the step names its `configuration` when the collector has more than one, and a top-level `configurations` section, validated offline against each component's `CONFIG_SCHEMA` in preflight, creates or updates them; the step's `secrets` field stays strings (`req-tap-cares-runconfig-boot` in `tap_cares/specs/spec-tap-cares-run-configuration.md`, Proposed).
- Steps run **strictly in declared order, sequentially, no overlap**. The declared order is load-bearing: a collector that reads another collector's output must be ordered after it so its edges mint in one boot pass (the established collector-pipeline dependency, stated generically).
- v1 default arrangement mirrors today: all `seed-plugin` steps, then `fire-collector` steps. The step model deliberately permits **interleaving** (seed a plugin, fire its collectors, seed the next) so that a plugin whose collector depends on a prior plugin being fully *online and collected* can be expressed without restructuring.
- **Open seam (let samsite teach us):** whether `fire-collector` stays a top-level population step or migrates into a plugin-owned "after I am online, fire these" hook is deferred. The step model is chosen so either outcome is a later refinement, not a rewrite. v1 does not require plugin-owned collector hooks; it only refuses to foreclose them.
- A `seed-plugin` step naming an unknown plugin slug or an unknown `bundle`, or a `fire-collector` step naming an unknown collector key, fails loud in **pre-resolution** — which runs against in-memory registries (the plugin manifest, the `tap_cares` collector registry) **before any grid mutation, including the collector-node reconcile**. A malformed profile therefore aborts without writing or updating a single node (`req-boot-population-4`). An unknown `bundle` is a hard error rather than a silent zero-bundle no-op, so a typo in boot config cannot become a green boot with missing seed data.
- **Runtime availability (plugin refactor, `req-boot-install-section`).** When installable plugins land, pre-resolution additionally fails loud if a `population` step names a plugin that is not actually installed/registered/migration-applied — the runtime half of the two-layer drift guard (the static half, "every `population` slug is also in `install`", runs earlier in pre-boot, before `migrate`). This is the same in-memory, abort-before-mutation pre-resolution generalized to "declared in population but not on the instance."

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-population-1 | Ordered Steps | Proposed | Population is an ordered list of steps applied strictly in order, sequentially. | |
| req-boot-population-2 | Two Step-Types | Proposed | v1 step-types are `seed-plugin` and `fire-collector`. | |
| req-boot-population-3 | Interleaving Permitted | Proposed | The model allows seed/fire steps to interleave, not only seed-all-then-fire-all. | |
| req-boot-population-4 | Unknown Key Fails | Implemented | An unknown plugin slug, collector key, or `bundle` name aborts in pre-resolution — before any grid mutation, including the collector-node reconcile. | |
| req-boot-population-5 | Collector Semantics Absorbed | Proposed | `fire-collector` preserves `run_collection`, `on_failure`, and ordered-firing semantics. | |
| req-boot-population-6 | GRIFT Convergence Explicit | Proposed | `seed-plugin` convergence is bounded by GRIFT batch identity: version-bumped batches converge; a DEBUG-only force/reimport serves dev; production never blind-force-reimports; edited-but-not-bumped must not silently skip-as-success. | |
| req-boot-population-7 | Runtime Plugin Availability | Implemented | The registered dimension holds via `resolve_tap_plugin` pre-resolution: a package-mode `population` plugin not installed is absent from TAP_PLUGINS → not in INSTALLED_APPS → not registered → fails loud. Explicit migration-applied assertion is a thin future extension. | Plugin refactor |

---

### Search Read-Only Role Provisioning
----
RID: `req-boot-search-role`  

Status: `Implemented`

Boot provisions the dedicated least-privilege database role that the read-only search
connection authenticates as (`req-grid-search-readonly-role.sec`). It runs after migrations
settle — so every plugin table exists — and grants the role `SELECT` on exactly the
Gryphon-searchable tables plus the grid spine, deriving that set from the searchable
registry (`req-grid-traversal-exec-searchable.sec`) rather than a hand-maintained list.

#### Implementation

- **Ordering.** The step runs inside `manage.py boot`, which the entrypoint runs *after*
  `migrate` (`req-boot-preboot`: `uv sync → pre-boot → migrate → manage.py boot`). All
  plugin tables therefore exist, and the app registry (hence the searchable registry
  populated at `__init_subclass__`) is loaded, when the grant set is computed.
- **Idempotent, re-run every boot** (`req-boot-idempotent`). The step: ensures the role
  exists (`CREATE ROLE ... LOGIN` if absent, password from a `tap_cares` secret), `REVOKE`s
  all table privileges from it, then `GRANT SELECT` on the computed set (searchable model
  tables + `tap_entity`, `tap_edge`, `tap_entity_type`, `tap_dimension`). Re-running
  reconciles the grant to the current searchable set, so a plugin added since last boot is
  covered (or, if newly un-searchable, revoked) without manual steps.
- **Authority.** The GRANT is issued by the bootloader connecting as the table-owning
  application role (which holds grant authority), not as the read-only role itself. The
  read-only role never holds DDL or write privileges.
- **Resource GUCs pinned in the same step.** After the grants, the step pins the
  resource-bound GUCs on the role via `ALTER ROLE <role> SET statement_timeout=… SET
  lock_timeout=… SET temp_file_limit=… SET work_mem=…`
  (`req-grid-traversal-exec-resource-bounds.sec`, `req-grid-search-readonly-role.sec-6`).
  Values come from configuration with conservative defaults; the `ALTER ROLE … SET` is
  idempotent, so re-running boot converges them like the grants.
- **Connection-privilege posture is explicit, not defaulted.** The step sets the role's
  database/schema privileges deliberately rather than inheriting Postgres defaults: `GRANT
  CONNECT` on the TAP database and `GRANT USAGE` on the schema(s) holding the searchable +
  spine tables (so `SELECT` is reachable), and **`REVOKE TEMP`/`TEMPORARY` on the database**.
  Revoking temp closes the residue that `default_transaction_read_only` leaves open — a
  read-only transaction may still write *temporary* tables, so the role is denied temp-table
  creation at the privilege layer rather than relying on it to be harmless. The role holds no
  privileges on any non-searchable schema.
- **Fail-safe direction.** A searchable table that is somehow not yet granted is simply
  unreadable (a `permission denied`, caught loud by `req-grid-db-permission-flaw.sec`),
  never over-exposed. Under-grant is a visible CI/runtime failure; over-grant cannot happen
  because the set is derived, not authored.

**Landed vs. deferred in v0 (honest scope).** The role, the model-layer-derived `SELECT` grants,
the idempotent reconcile, the owner-issued authority, and the role-pinned resource GUCs are
**built** (`tap_grid/search_role.py`, provisioned in the boot grid-infra phase). Two parts of
the *target* design above are not yet built and remain `Proposed`:

- **Grant set is the full grid-table classification, not a narrower searchable subset.** The
  opt-in searchability gate (`req-grid-traversal-exec-searchable.sec`) is `Proposed`, so
  `GRYPHON_SEARCHABLE` does not exist yet; the grant set is derived from the grid-table
  classification (`GRID_TABLE_ROLE` via `tap_grid/grid_tables.py`, the shared single source
  of truth also consumed by the ORM read backstop — `req-grid-table-classification.sec` in
  `spec-grid-security.md`, incl. its provision-time reconcile against tables that actually
  exist). "Searchable" ≡ "every grid table" until the gate lands and narrows it. This is
  broader than the eventual target but still strictly grid-only — the fail-safe direction
  holds.
- **`REVOKE TEMP`/`TEMPORARY` is not yet issued** (`req-boot-search-role-7`, `Proposed`). The
  read-only-transaction temp residue is currently bounded by the role-pinned `temp_file_limit`
  (a 1 GB hard cap on spill), not closed at the privilege layer. Revoking `TEMP` interacts
  with the default `PUBLIC` grant (it would have to be revoked from `PUBLIC`, touching the app
  role too), so it is deferred to a reviewed change rather than added blind here.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-search-role-1 | Runs After Migrate | Implemented | The step runs after `migrate` completes, so every plugin table exists before grants are computed. | Guaranteed by the entrypoint order. |
| req-boot-search-role-2 | Grant Set Derived From Registry | Implemented | The granted tables are computed from the `GRYPHON_SEARCHABLE` registry plus the fixed spine tables, not a hand-maintained allowlist. | |
| req-boot-search-role-3 | Idempotent Reconcile | Implemented | Re-running the step converges the role's grants to the current searchable set (adds new, revokes removed) with no manual action. | |
| req-boot-search-role-4 | Least Privilege | Implemented | The provisioned role holds only `SELECT` on the granted set — no write, no DDL, no other tables. | |
| req-boot-search-role-5 | Issued By Owner Role | Implemented | Grants are issued by the table-owning application role; the read-only role never gains privilege-granting authority. | |
| req-boot-search-role-6 | Resource GUCs Pinned On The Role | Implemented | The same step pins `statement_timeout`, `lock_timeout`, `temp_file_limit`, and `work_mem` on the role via idempotent `ALTER ROLE … SET`, from configuration with conservative defaults. | Realizes `req-grid-traversal-exec-resource-bounds.sec` at the role. |
| req-boot-search-role-7 | Connection Privileges Set Explicitly | Proposed | The step grants `CONNECT` on the database and `USAGE` on the searchable/spine schema(s), and revokes `TEMP`/`TEMPORARY` on the database, so temp-table creation is denied at the privilege layer (closing the read-only-transaction temp residue) rather than defaulted. | Least-privilege connection posture. |

#### Future
- When the fuller phase order lands (`req-boot-phases`), this step is a natural member of a
  grid/infrastructure phase; in v0 it attaches as a post-migrate provisioning step.
- **Least-privilege DB-role decomposition (backlog).** Today a single "god" DB role owns the
  tables and is used for boot, migrations, grants, *and* runtime app queries — an
  owner-by-convenience, not by design. `sec-5` above (`Issued By Owner Role`) leans on that
  owner. The backlog item is to split it into three scoped roles: (1) a **bootstrap /
  migration role** holding only the DDL + `GRANT` authority that plugin install and `migrate`
  need, used exclusively by `manage.py boot` / `migrate` and never at runtime; (2) a
  **runtime application role** holding DML only (no DDL, no ownership) for the web app's
  writable `default` connection; (3) the read-only search role (`tap_search_ro`,
  `req-grid-search-readonly-role.sec`) already planned. Payoff beyond least privilege: if the
  *runtime* role is not the table owner, PostgreSQL Row-Level Security policies apply to it
  **without** needing `FORCE ROW LEVEL SECURITY`, directly de-risking the RLS owner-bypass
  edge named for the future dimension-scoping work (`spec-security-posture.md`). Deferred, not
  built; the bootstrap role still needs DDL (migrations create/alter tables), so it is
  privileged but boot-scoped and distinct from the runtime identity.

---

### Collector Await Timeout
----
RID: `req-boot-collector-timeout`  

Status: `Implemented`

A `fire-collector` step awaits its collector's job to a terminal state for a bounded time; the bound is configurable per step.

#### Implementation

- Each `fire-collector` step may declare an optional integer `timeout_seconds`; the bootloader passes it to `tap_cares.services.fire_collector_and_await`. A collector that does not reach a terminal state within the bound is a step failure (subject to the population `on_failure`), not an indefinite hang.
- When a step omits `timeout_seconds`, the bootloader applies a single default (`DEFAULT_COLLECTOR_TIMEOUT_SECONDS`, 90s) — deliberately short so snappy collectors finish well inside it; a slow collector (a full cloud pull) declares a higher value on its step (e.g. the samsite record gives boto3 / samsite-compliance 300s).
- **Backlog:** the better long-term home for the *default* is the collector itself — a per-collector `COLLECTION_TIMEOUT_SECONDS` class default on `CollectorBase` (mirroring the existing `SELF_TEST_LIVE_CHECK_TIMEOUT_SECONDS`) that the step-level `timeout_seconds` overrides. v0 uses the single bootloader fallback; the per-collector default is deferred until a collector needs it.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-collector-timeout-1 | Per-Step Timeout | Implemented | A `fire-collector` step's optional `timeout_seconds` bounds the await; exceeding it is a step failure, not a hang. | |
| req-boot-collector-timeout-2 | Default When Unset | Implemented | A step with no `timeout_seconds` uses the bootloader default (90s). | |
| req-boot-collector-timeout-3 | Per-Collector Default | Proposed | A per-collector `COLLECTION_TIMEOUT_SECONDS` default that the step overrides. | Backlog |

---

### Per-Collector Boot Criticality
----
RID: `req-boot-collector-criticality`  

Status: `Proposed`

A `fire-collector` step can declare its own boot-criticality — *critical* (a failed run aborts boot) or *best-effort* (a failed run is logged and boot continues) — overriding the profile-wide default.

#### Implementation

> **Backlog — not built in v0.** Captured here so the boot-criticality model is consistent across boot sections.

- **Today (v0):** boot-criticality for collectors is **profile-wide**, not per-collector. `on_failure` lives on the `BootProfile` (default `"abort"`, `tap_boot/profile.py`); a failed `fire-collector` step aborts boot when `on_failure="abort"` and otherwise is collected and reported (`req-boot-population-5`). A `FireCollectorStep` carries no criticality field, so a single profile is all-or-nothing: *every* fired collector is critical, or *none* are. This is sufficient for the binary "this standup's collectors are critical" case.
- **The gap:** a profile cannot mix criticalities — e.g. "the AWS pull is critical (abort if it fails), but the GitHub pull is best-effort (continue)". The natural shape is a per-step field on `FireCollectorStep` (e.g. `critical: bool`, or a per-step `on_failure`) that **overrides** the profile-level `on_failure`; the profile default is retained when a step omits it.
- **Auth parity (the motivating rationale):** auth already has *per-provider* boot-criticality via `critical_for_boot` (`req-tap-auth-providers-6`). Collectors should reach the same granularity so the two surfaces share one mental model: each fired/configured thing declares whether its failure blocks standup or merely degrades a running instance.
- **Relationship to health / partial-instance default (cross-ref the secrets discussion):** the *default* posture agreed for collectors is **health-degrade, not boot-block** — a collector that is **not** a `fire-collector` step never runs at boot and so never blocks it; its missing-secret / upstream failure surfaces through that consumer's own health probe (the per-consumer conditional-secret-validation pattern, `spec-tap-cares-secrets` → *Shared Resolver* discussion and the auth-providers health probe) and loudly when it next runs. This requirement is only about the **opt-in** path: putting a collector in the boot profile *and* choosing whether that specific collector's failure is fatal. A collector that can't run because its secret is missing/malformed is a step failure; per-step criticality decides whether that aborts boot or degrades.
- **Deferred because** no current standup needs mixed criticality in one profile; the profile-wide `on_failure` covers today's needs. Lands when a real profile must hold both a critical and a best-effort collector.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-collector-criticality-1 | Per-Step Criticality | Proposed | A `fire-collector` step may declare its own criticality, overriding the profile-level `on_failure`. | Backlog |
| req-boot-collector-criticality-2 | Auth Parity | Proposed | Collector per-step criticality mirrors auth's per-provider `critical_for_boot` so both share one boot-criticality model. | Backlog |
| req-boot-collector-criticality-3 | Default Preserved | Proposed | A step without explicit criticality inherits the profile `on_failure` (default `abort`); a collector absent from the profile never blocks boot. | Backlog |

---

### Identity Section
----
RID: `req-boot-identity`  

Status: `Proposed`

If no keystone exists on the grid at boot, the bootloader lays down a generic instance keystone so a zero-touch standup is always self-described; it never overrides a keystone that already exists.

**Not the record's `identity` block.** Since tap#1731 the record's top-level `identity` key declares the installation's grid id and secret key ([`req-tap-bake-identity-declared`](spec-tap-baked-instance.md#the-record-declares-the-identity)). The keystone fallback below, if built, is declared under a different key.

#### Status Details

**Backlog, not critical path.** A deliberately deferred refinement (formalized here from a shot-from-the-hip idea). In v0 the instance keystone comes from plugin GRIFT — the samsite bundle already lays down the "Samsite" keystone (`spec-grid-keystone.md`), read oldest-first as the foundational context. Boot writes no keystone in v0.

#### Implementation

- The fallback is owned by `tap_boot` (a future `identity` phase) and writes through the `tap_grid` keystone service as the `tap_bootloader` actor.
- It is **create-if-absent only**: if any keystone already exists on the grid, boot leaves it untouched (the plugin-GRIFT or operator keystone wins). Only an empty grid gets the generated keystone.
- The generic keystone is built from profile envelope metadata (a `title` + `description` describing the instance) plus the grid identity, and ships a `context_schema_json` documenting its `context_json` to satisfy the keystone self-describing contract (`req-grid-keystone-validation`). Adding that `title`/`description` to the profile envelope is part of this backlog item.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-identity-1 | Generate If Absent | Proposed | If no keystone exists at boot, a generic instance keystone is generated from profile metadata; an existing keystone is never overridden. | Backlog |
| req-boot-identity-2 | Self-Describing | Proposed | The generated keystone ships `context_json` paired with a `context_schema_json` that validates it. | Backlog |

---

### Idempotent Re-Apply
----
RID: `req-boot-idempotent`  

Status: `Implemented`

Re-applying a profile converges the instance to the declared state without duplication or error.

#### Implementation

> **v0:** relies on the underlying ops already being idempotent in practice (`sync_auth` hard-sync, `reconcile_collector_nodes`, GRIFT batch-identity dedup, collector upsert/OCC). The **formal** convergence contract + convergence tests below are deferred.

- Boot is safe to re-run, but idempotency is scoped to **declared domain state**, not operational/audit state. Re-applying the same profile converges the declared resources — no duplicated nodes/edges/actors/keystones, no hard error — but operational records *do* and *should* append: log lines, boot events, `CollectionJob`s, entity history/versions, timestamps, and any FLIP records are an append-only audit trail of each run, not domain state to converge. "Same instance state" means same *declared* state; the audit trail honestly shows that boot ran twice.
- Each section handler is responsible for its own declared-state convergence: auth capability sync is a hard-sync, initial-admin is add/update-only (`req-tap-auth-boot`), identity keystone is create-or-update (`req-boot-identity`), `seed-plugin` converges only as far as GRIFT batch identity allows (`req-boot-population`), `fire-collector` re-collection converges via the collector's own upsert/OCC behavior.
- Convergence, not blind replay: a re-apply updates changed declared resources and leaves the rest, rather than re-creating from scratch; it does not suppress the operational append trail.
- Idempotency is what makes zero-touch standup re-runnable after a partial failure: fix the cause, re-run the same profile.
- **Roll-forward recovery, never roll-back.** An aborted standup leaves a valid waypoint, not a corrupt state: a migrated-but-unpopulated database is *incomplete, not inconsistent* (empty schema satisfies every constraint; partial population is prevented by `req-boot-population-4`'s abort-before-mutation). Recovery is therefore always **fix-config-and-re-run**: `migrate` is forward-idempotent (already-applied migrations skip; the fixed re-run converges), so abort-at-any-point → re-run converges. The platform never reverse-migrates to recover — reverse migrations are lossy (industry consensus is forward-only in production; rolling back schema after data exists risks data loss). Migrations stay reversible *where it is free* (`RunPython.noop`) as dev-convenience hygiene, but recovery never *depends* on reversal. The one case roll-forward cannot cover — a migration/upgrade that succeeds but is destructive or wrong — is covered by restoring the pre-migrate snapshot (`req-boot-snapshot`), not by reversal. **No transaction is held open across `migrate` + `population`**: that is not expressible across two process steps, Postgres already gives per-migration DDL atomicity, and holding `ACCESS EXCLUSIVE` across population's collector I/O would cascade locks — best practice is short transactions, non-DB work outside them.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-idempotent-1 | Declared State Converges | Proposed | Re-applying converges declared domain state (no duplicated domain objects, no error); operational/audit records (logs, boot events, jobs, history, FLIP) may append. | |
| req-boot-idempotent-2 | Section-Owned | Proposed | Each handler owns its own declared-state convergence semantics. | |
| req-boot-idempotent-3 | Roll-Forward Recovery | Implemented | Realized by the entrypoint order: pre-boot → `migrate` → (spawn-time) `boot`; no transaction spans them, `migrate` is forward-idempotent, and nothing reverse-migrates or auto-restores. Destructive-migration recovery is the human snapshot restore. | On pristine stores the initializer's seed load takes `migrate`'s place in this order, with its own durable progress ([`req-tap-bake-initializer`](spec-tap-baked-instance.md#one-initializer-per-installation)) |

---

### Config-As-Code Trust Model
----
RID: `req-boot-trust`  

Status: `Implemented`

Boot config is trusted at the same level as application code. Guards defend against malformed profiles, not against the operator.

#### Implementation

- Boot is **zero-touch and lights-out**: no interactive prompts, ever. The profile fully declares intent; the bootloader applies it without human interaction.
- Boot config is **code-level-trusted**: a privileged operator's profile may declare powerful, destructive changes (keystone overwrite, capability prune, user deactivation). The bootloader does **not** sandbox the operator's intent and makes no attempt to defend against a malicious boot config — that trust boundary is the same one we extend to module code.
- The guards that exist — full-profile validation, `--dry-run`, idempotent convergence, loud failure — are for **correctness and operability**, not security against the operator. Their job is to stop a *malformed* profile from silently bricking an unattended, zero-touch standup, not to second-guess a *well-formed* one.
- This is the boot analogue of the auth recovery-floor doctrine (`req-tap-auth-policy`): some layer is trusted-by-design so the system can be stood up and recovered; boot is that layer for instance state.
- Generating a profile (interactively or via a helper) is explicitly **out of scope and deferred** — boot only ever *applies* config-as-code. (See Backlog: profile generator.)

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-trust-1 | Zero-Touch | Proposed | Boot never prompts; it applies a declared profile without interaction. | |
| req-boot-trust-2 | Operator-Trusted | Proposed | Boot does not sandbox the operator; destructive declared changes are permitted. | |
| req-boot-trust-3 | Guards Are Anti-Footgun | Proposed | Validation/dry-run/idempotency defend against malformed profiles, not the operator. | |

---

### The Record Is The Operator's Voice
----
RID: `req-boot-record-operator`

Status: `Proposed`

`req-boot-trust` already trusts a boot record as it trusts code. Several later requirements were still written for an operator at a shell: switching a route on (`req-tap-api-route-switch`), placing a signing key (`req-boot-secrets`), registering an agent's client (`req-tap-auth-oauth-clients`). An install defined wholly by its record, such as a product image in a Codespace or the local compose file, has no such person. For that install the record's author is the operator.

Owner ruling 2026-12-13, Q79, verbatim: "Q79: a yes, b yes, c yes, d yes, e explain more about what this entails? are we weakening / bypassing any security here?" Item a, as put to the owner: on installs nobody logs in to, the boot record is the operator's voice (tap#1903).

#### Implementation

- **Only what a field carries.** A record decides an operator's decision only through a field the schema names for it and describes. Nothing is inferred from a record's kind, from another field, or from a field's absence (explicit over silent defaults).
- **The decisions a record may make in an operator's place** are listed here, and the list grows only by amending this requirement: turning a non-session API route on (`req-boot-api-routes`); having the install mint a secret it can generate for itself ([`req-tap-bake-minted-secrets`](spec-tap-baked-instance.md#the-install-mints-what-it-can-generate)). Two more are written down and parked, not to be built yet (Owner ruling 2026-12-13, Q85, verbatim: "85 a yes, b yes, c yes, d yes, e yes", items b and c): accepting loopback origins for agent sign-in (`req-tap-auth-oauth-loopback`) and declaring the hosts allowed to identify agent clients (`req-tap-auth-oauth-clients`).
- **Every such knob follows the ladder** of `req-boot-variable-resolution`: the environment over the record, with a flag above both only on the command that reads the setting (a setting the running server reads takes no flag, `req-boot-variable-resolution-6`), the environment name made by the one rule (`TAP_BOOT_<SECTION>__<KEY>`), and the effective value recorded with its source. Owner note 2026-12-13, verbatim: "are we following the approach that we allow boot record, flag, and environment variable for settings? this should be the standard pattern for most of these knobs." The last rung is absent, never a built-in default: a knob no layer sets leaves the decision unmade (as `req-boot-ai-section-4` does for the bounds). Three follow-ups are ruled; d and f have since been built and e follows from them (Owner ruling 2026-12-13, Q86, verbatim: "coalfire dc: yes, 6 yes, stated, 8 yes / atc 2 yes, e yes, f yes" (read by the coordinating session as D3 yes, D6 yes as stated, D8 yes; and its own items d, e and f yes)): **d**, `auth.agent_oauth`'s own settings (enabled, both lifetimes, the signing key's name), once read from the record only, are on the ladder (tap#1909, `req-boot-variable-resolution-9`); **e**, an environment variable may therefore make one of these decisions, a route switched on by `TAP_BOOT_API__ROUTES` included, with its source recorded; **f**, the flag layer (tap#1910), since built: see `req-boot-variable-resolution`, which also says why a flag is refused for a setting the running server reads. Before f, `manage.py boot` had flags wired by hand beside the ladder, `--profile` over `TAP_BOOT_PROFILE` and `--collections`, while `resolve_var` at that time reserved its flag layer; owner note, verbatim: "i thought we already had a flag configuration for some of the variables. take a look at what's already built and standardize the implementation." So f audited every boot flag and knob first and ended with one implementation. Where the act is recorded as the record's (`-2`), a value that came from the environment is recorded with that source beside the record's id. A declaration that is an entry of a list of objects, such as one `secrets` entry's `source`, is structure, not a scalar knob, and stays the record's alone; each requirement says which its field is.
- **Recorded as the record's act.** Where the operator's act is recorded with who and when, the record's act is recorded with the profile id, the record's digest and the boot run, never with a person's name and never with the bootloader actor alone.
- **A person's later act wins until the next boot.** A command run by a person after boot changes the state as it does today. The next boot applies the record again (`req-boot-idempotent`).
- **Who this trusts.** Whoever can change the record an install boots from is an operator of that install. That was already so for plugins, auth providers and roles; these fields add the agent-facing surface to it, and each field's schema description says so.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-record-operator-1 | Listed, Not Inferred | Proposed | Each decision in the list above is made only by its own schema field; a record without the field leaves the decision exactly as an install with no operator act has it. | Owner ruling 2026-12-13, Q79a. |
| req-boot-record-operator-2 | The Record Is Named | Proposed | The stored record of each such act names the profile id, the record's digest and the boot run. | |

---

### Routes On From The Record
----
RID: `req-boot-api-routes`

Status: `In Development`

A record names the `tap_api` mounts that serve non-session credentials. Owner ruling 2026-12-13, Q79, verbatim: "Q79: a yes, b yes, c yes, d yes, e explain more about what this entails? are we weakening / bypassing any security here?" Item c, as put to the owner: a record field turns named routes on at boot, recorded as the record author's act (tap#1905). It amends `req-tap-api-route-switch` (`tap_api/specs/spec-tap-api-v0.md`), whose "Installs off" stays true for a record that names no route.

```json
"api": {"routes": ["mcp"]}
```

#### Implementation

- **On the ladder.** `api.routes` resolves through `resolve_var`: `TAP_BOOT_API__ROUTES` in the environment, a comma-separated list of labels, wins over the record's list; a flag is refused for it (`req-boot-variable-resolution-6`). An empty or blank variable counts as absent and falls through to the record, so the environment cannot spell an empty list: only a record's `"routes": []` is the list that switches every mount off. A variable that is set and names no label (only commas and spaces) is refused, never read as that empty list, and so is a list that names a label twice. The boot record carries the effective list and its source (`variables`, section `api`, key `routes`).
- **Schema.** A top-level `api` object, no unknown keys, with `routes`: a list of app labels, each described as "serves bearer or signed requests from outside this install". The schema checks each label's form. Whether a label is a registered non-session mount is checked at the resolve stage, for a list from either layer: before the boot's first write and under `boot --check`, as an unknown plugin or collector key is. A session-only mount is refused there too.
- **After the settings.** Boot switches the routes in a phase of its own, `api`, after the population phase, where the `configurations` entries are applied, so a route's own settings exist when its preflight runs. A record with no population steps reaches it too. A boot given no record (`--allow-empty`) switches nothing: there is no record to name as the actor.
- **Also after a failed population.** The phase runs when the population phase failed, with a `BootError` or any other exception, and the population failure is then raised unchanged. After a failed population the phase only takes away: a named route whose preflight fails is switched off and an omitted one is switched off, but a named route whose preflight passes is left as it was and never newly switched on, because the settings that preflight read may be an earlier boot's. Without this a route on from an earlier boot would stay on through a boot whose record can no longer vouch for it.
- **Owned by `tap_api`.** `tap_api/boot.py` reads the list and applies it; the bootloader carries the section and calls it, as it does for `web` and `ai`.
- **Through the same preflight.** Boot runs the app's `api_route_preflight()` as `manage.py api_route on` does. It is not skippable from the record. A preflight that raises has vouched for nothing: it is a refusal like a reported problem, the route ends off, and the other mounts are still switched. Only the exception's type is logged and reported, never its text.
- **Each switch on its own.** The mounts the list omits are switched off first. A switch write that raises is that mount's own failed step, naming the exception's type and what the switch reads now; the other mounts are still applied and the phase fails. While a mount the list omits is still on because its write failed, no named route is newly switched on. A switch that cannot be read after its failed write is not taken as off: its state is unknown, the step says so and carries no `serving` value, and the same hold applies.
- **A failed preflight ends with the route off, whatever it was before.** The command refuses before it touches the stored state, so a route switched on by an earlier boot would stay on. Boot does not reuse that behaviour: a named route whose preflight fails is switched off and that flip is recorded as the record's act (`ApiRoute.record_act`: the profile id, the record's digest, taken from the parsed record this boot applies and not from a second read of the file; a boot with no digest or no boot run id, such as a profile built in code or a caller that passes no boot record, is refused before any write when a route list is in effect, the boot run and the list's source, kept per flip by the row's history beside the bootloader actor; null on a person's flip), so a record never keeps serving a route it can no longer vouch for, also when the phase's failure rule lets the start continue.
- **A refused route fails the boot's API step,** named in the boot log and the boot record (one `api-route` step per switched mount) with each problem. Every switched mount is made to match the list first, so a refused route never leaves another one unswitched; then the phase fails and the boot ends as a boot with a failed population step ends, with a non-zero exit. No new failure rule is made here.
- **The list is the whole truth (D3, decided).** Owner ruling 2026-12-13, Q86, verbatim: "coalfire dc: yes, 6 yes, stated, 8 yes / atc 2 yes, e yes, f yes" (read by the coordinating session as D3 yes, D6 yes as stated, D8 yes; and its own items d, e and f yes). Where an effective list exists, from the record or the environment, a registered non-session mount it does not name is switched off at boot, so a list can also take a route away and two boots converge. An empty list switches every such mount off. Where no layer supplies a list, nothing is switched.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-api-routes-1 | On At Boot | In Development | A record naming `mcp` in `api.routes`, with the route's settings and bounds in place, serves `/api/mcp/` after its first boot with no command run. | Owner ruling 2026-12-13, Q79c. Tested on the switch's stored state with stand-in mounts; a real `/api/mcp/` answering after a first boot is first run in the rampart-20x-playground local compose stack (rampart-20x-playground-tap#200). |
| req-boot-api-routes-2 | Preflight Still Refuses | Implemented | With a required setting or bound unset, the same record leaves the route off, and the boot log and record name each problem. | |
| req-boot-api-routes-6 | A Failed Preflight Switches Off | Implemented | A route on from an earlier boot, whose preflight fails at a later boot of the same record, is off after that boot, with the flip recorded as the record's act, whether or not the start continues. | AI review of PR# 1908 - tap, round 1. |
| req-boot-api-routes-3 | The Record Is The Actor | Implemented | The switch's history row for that flip names the profile id, digest and boot run (`req-boot-record-operator-2`). | |
| req-boot-api-routes-4 | Unknown Label Refused | Implemented | A label that is not a registered non-session mount fails profile validation, naming it. | |
| req-boot-api-routes-5 | Absent Changes Nothing | Implemented | With no effective list, neither an `api.routes` in the record nor `TAP_BOOT_API__ROUTES`, boot switches nothing: a fresh grid has no recorded state, and state a person set earlier stays as it was. | `req-tap-api-route-switch-1`. Reworded after the AI review of PR# 1908 - tap, round 3: absence is of the effective list. |
| req-boot-api-routes-7 | The Environment Alone | Implemented | A record with no `api` section, booted with `TAP_BOOT_API__ROUTES=mcp`, has `mcp` on after boot when its preflight passes, recorded with source `env` beside the record's id. | Owner ruling 2026-12-13, Q86 e. |
| req-boot-api-routes-8 | The List Takes Away | Implemented | A mount on from an earlier boot, absent from a later boot's effective list, is off after that boot; an empty list switches every registered non-session mount off. | D3, owner ruling 2026-12-13, Q86. |

---

### Secret References Only
----
RID: `req-boot-secrets`  

Status: `Implemented`

Boot profiles reference secrets; they never contain them.

#### Implementation

- Profile sections that need secrets carry **references** to keys under `TAP_SECRETS_ROOT`; the referenced secret is resolved at apply time by the owning handler. One exception, added 2026-12-13: an entry whose `source` is `mint` is kept in the installation volume, never under `TAP_SECRETS_ROOT`, and the runtime reads both places ([`req-tap-bake-minted-secrets`](spec-tap-baked-instance.md#the-install-mints-what-it-can-generate)). The record still carries a reference and never a value.
- Secret values are never embedded in profile files and never persisted to the database (consistent with `req-tap-auth-providers` secret handling).
- A reference to a missing secret fails loud at apply (and is surfaced by `--dry-run` where the check is offline-safe).
- Boot logging redacts secret values (`req-boot-report`).
- `req-boot-required-secrets` (Proposed) layers a declared requirements *manifest* on this rule: secret **identities** may be listed up front; values still never appear.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-secrets-1 | References Only | Proposed | Profiles carry secret references, never values; a referenced envelope lives under `TAP_SECRETS_ROOT`, or, for an entry whose `source` is `mint`, in the installation volume. | Reworded 2026-12-13 for `req-tap-bake-minted-secrets`. |
| req-boot-secrets-2 | Missing Secret Fails | Proposed | An unresolved secret reference fails loud at apply. | |

---

### Required Secrets Declaration
----
RID: `req-boot-required-secrets`  

Status: `Implemented`

> **Built 2026-08-09.** Schema: `required_secrets` + fire-collector `secrets` refs in `tap_boot/schemas/boot.schema.json` (every field described). Parsing + the two coherence rules: `tap_boot/profile.py` (`RequiredSecret`, `_validate_secret_coherence` — rule A enabled-scoped so the rules compose; see the docstring). Offline check: `tap_boot/orchestrator.py:_preflight_required_secrets`, resolving through the loaded envelope registry (`tap_cares.secrets.resolve_secret`) so the check cannot drift from what boot's collectors actually resolve; blocked collectors skip their live self-test and fail with the offline reason. First declaring profile: the samsite record (since 2026-08-09 in-package at `tap_plugin/samsite/boot/samsite.boot.json` in `tap-plugin-samsite`; aws_core:boto_collector kind `aws_static_access_key` — the on-disk reality of the reference deployment, NOT `aws_assumed_role`; the note names the cross-account swap — plus github_core:collector kind `github_pat`). Profile sweep 2026-08-09: samsite is the only shipped profile firing collectors; core/core_dev/core_ci/soak are seed-only, operator_sso consumes its OIDC secret via the auth section (outside this contract — see the auth-section boundary note below). Covered by `tap_boot/tests/test_profile.py` + `test_orchestrator.py`. The provisioning walkthrough consumer landed same day: `tap_boot/skills/provision-secrets/SKILL.md` (core-side by design — needed at spawn time when only core exists; plugin-shipped skills are never surfaced by wire-skills).

A boot profile declares, in one top-level list, every secret its composition requires — so "what must be provisioned before this profile can stand up" is answerable by reading the profile, from a bare clone, without booting a container or touching the network.

**The gap this closes.** The collector-readiness preflight (`req-boot-obs-preflight`) already catches a dead or absent credential in seconds, in-container, via live self-tests — but it answers *"is this credential alive?"*, not *"what must a fresh operator mint before first boot?"*. A fresh host discovers the requirements only by booting into the failure, and provisioning guidance (the get-started flow, a secrets walkthrough skill) has no machine-readable source to enumerate. The declaration is that source: the offline, host-readable half of the credential story, layered under the live self-test which stays authoritative for liveness.

```json
{
  "required_secrets": [
    { "scope": "aws_core", "key": "boto_collector", "kind": "aws_assumed_role",
      "note": "Cross-account read-only role; mandatory External ID." },
    { "scope": "github_core", "key": "collector", "kind": "github_pat",
      "note": "Fine-grained PAT, read-only, scoped to the collected org." }
  ],
  "population": {
    "steps": [
      { "type": "fire-collector", "key": "github_core:github_core",
        "secrets": ["github_core:collector"] }
    ]
  }
}
```

#### Implementation

- **Top-level manifest.** `required_secrets` entries carry exactly the envelope identity — `scope`, `key`, `kind` (`req-tap-cares-secrets-shape`) — plus a one-line least-privilege `note`. References only, never values (`req-boot-secrets`); never minting prose (the how-to-mint walkthrough lives with the kind's consumer-owned schema and the provisioning skill, `req-tap-cares-secrets-consumer-kinds`). Every schema field carries a description.
- **Bare consumption refs.** A population step that resolves a secret at run time declares it as `secrets: ["<scope>:<key>"]` — bare strings, deliberately **not** objects: the ref is the entire step-level surface, so per-collector configuration cannot creep in through this door (that is its own future need, `req-boot-collector-criticality` territory). The install section's per-source `credential` key (`req-tap-plugin-arch-source-secret-6`) remains its own pre-boot declaration and is untouched by this requirement.
- **Coherence, checked not trusted.** The dual declaration is kept honest the same way `BUILD_BAKED_PLUGIN_SLUGS` is kept honest against `INSTALLED_APPS` — by a guard, making it a checksum rather than a drift point. Two fail-loud rules under the v0 validation posture (`req-boot-validate`: shape + unknown key fails loud): a step ref with no matching entry invalidates the profile; an entry referenced by no **enabled** step invalidates it as stale.
- **Necessity follows the composition.** The effective required set is: entries referenced by at least one enabled step. Disabling a step drops its requirement (and the stale rule demands removing the orphaned entry) — no waiver mechanism, no per-secret conditional logic in the profile.
- **Preflight placement.** Presence + kind-match of the effective set is checked at the head of the population preflight (`req-boot-obs-preflight-6`) — offline, before any live self-test call, joining the same batch verdict. The abort names every missing or kind-mismatched `scope:key` with its expected kind and `note`, never a value. Absent-secret (a provisioning gap, fix = mint it) is thereby distinguished from dead-credential (a liveness gap, fix = rotate it).
- **Offline-safe by construction.** Unlike the live self-test — deliberately excluded from offline validation — this check reads only the profile and the envelope files, so it belongs to any future `--dry-run` (`req-boot-validate`) and to host-side pre-checks: spawn may verify `TAP_SECRETS_ROOT` before standing anything up, and provisioning tooling enumerates needs from a bare clone. Host-side checks are advisory; the in-container preflight is authoritative (the container's mount is what boot will actually resolve from).
- **Doctrine fit.** This is *not* the static expected-secret list `req-tap-cares-secrets-conditional-validation` forbids: the forbidden shape is TAP itself keeping a global inventory (code-level or on-grid). A profile is one operator's config-as-code (`req-boot-trust`) declaring its own composition's dependencies — the same "the declaration IS the requirement" contract as the git source `credential` key (`req-tap-plugin-arch-source-secret-5`) — with conditionality carried structurally by which steps are enabled. `tap_cares` stays necessity-agnostic; `tap_boot` owns and enforces this contract; health probes remain the runtime authority.
- **Named AI/tooling consumers** (`spec-ai-integration.md`): the spawn host-check, the secrets-provisioning walkthrough skill, and the boot preflight all read this one declaration — no parallel inventory anywhere.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-required-secrets-1 | Top-Level Declaration | Implemented | A profile may declare `required_secrets`; each entry carries envelope identity (`scope`, `key`, `kind`) plus a least-privilege `note`; references only, never values; every schema field described. | |
| req-boot-required-secrets-2 | Bare Consumption Refs | Implemented | Population steps declare consumption as bare `"scope:key"` strings under `secrets`; no step-level secret configuration beyond the ref. | Anti-creep: per-collector config stays its own surface. |
| req-boot-required-secrets-3 | Refs Resolve | Implemented | A step ref with no matching `required_secrets` entry fails profile validation loud. | |
| req-boot-required-secrets-4 | No Stale Entries | Implemented | An entry referenced by no enabled step fails profile validation loud. | Disabling a step ⇒ remove its orphaned entry. |
| req-boot-required-secrets-5 | Preflight Presence + Kind | Implemented | Before population mutates, every entry referenced by an enabled step must resolve to an on-disk envelope with matching `kind`; joins the collector preflight's batch verdict; abort names `scope:key` + expected kind, never values. | `req-boot-obs-preflight-6`. |
| req-boot-required-secrets-6 | Offline-Checkable | Implemented | The declared check needs only the profile + envelope files: usable by dry-run validation and host-side pre-checks (spawn, provisioning tooling); the in-container check stays authoritative. | |
| req-boot-required-secrets-7 | Secrets Section With A Source | Implemented | The record's top-level `secrets` section replaces `required_secrets`; each entry declares `source` (`disk` or `aws_secrets_manager`) and, for `aws_secrets_manager` only, `secret_id`, a Secrets Manager name that is never an ARN. The schema has no value field. For one release `required_secrets` is still read, with a warning, and an entry without `source` reads as `disk` with a warning; declaring both sections is refused. | tap#1498 |
| req-boot-required-secrets-8 | Auth And Install Consumers | Implemented | An auth provider that takes client credentials (scope `auth`, key = its `secret` or id; a GitHub device-flow entry takes none, and neither does a `saml` provider) and an enabled install source's `credential` (scope `tap_plugins.source`) are consumers: their entries are not stale, and a consumer without an entry warns for one release before it becomes an error. | tap#1498 |
| req-boot-required-secrets-9 | Pointer Envelopes | Implemented | `python -m tap.secret_pointers --record --prefix` writes, into the secrets root TAP reads (`tap.secrets_root.resolve()`, never a directory named on the command line), one pointer envelope (identity, empty `data`, `metadata.source` and `source_ref`) per `aws_secrets_manager` entry, mode 0600; refuses, before writing anything, an ARN, a `secret_id` outside the required prefix (a path-segment boundary: `tap/acme` and `tap/acme/` both confine to `tap/acme/`, and a prefix with an empty segment is refused), a scope or key that is not a plain name, a hand-made envelope with the same identity anywhere under the root (it would be overwritten or would shadow the pointer), a file this module did not generate already at a pointer's destination, or a destination reached through a symlink; stages each file exclusively; and removes only pointers an earlier run generated. | tap#1498, `req-tap-aws-secrets-2` |
| req-boot-required-secrets-10 | Sourced Values In Memory | Implemented | The CARES startup loader and the auth providers' client-credential reader resolve a pointer envelope's value through the secret-source seam in memory, as install credentials already did; the file keeps empty `data`. | tap#1498, `req-tap-aws-secrets-5`; stage-0's token is tap#1512 |

#### Future

- **Auth and install secrets joined the contract (tap#1498, 2026-12-03).** Auth providers' client credentials and install sources' credentials are now consumers (`-8`). Auth still validates liveness its own way (`critical_for_boot` + the provider health probe, `req-tap-auth-providers`); the section only declares the pointer. The one-release warnings in `-7` and `-8` become errors in the following release.
- **Kind alternatives.** `kind` is single-valued, but an envelope slot may legitimately accept one of several kinds (aws_core's collector takes `aws_static_access_key` OR `aws_assumed_role`). The shipped samsite profile declares the reference deployment's actual kind and documents the swap in its `note`; if per-deployment kind-editing proves noisy, `kind` could become a one-of list — demand-gated.
- **Manifest conformance cross-check** (`req-tap-plugin-manifest-v0-secrets`, `spec-tap-plugin-manifest-v0.md`, Backlog): once plugins declare the secret kinds their collectors consume, a conformance check compares a profile's consumption refs against the union of what its enabled steps' plugins declare — catching both gaps (step needs a secret the profile never listed) and stale entries mechanically, closing the last hand-maintenance seam.
- Interplay with profile inheritance/composition (Backlog) when that lands: the coherence rules apply to the *effective* merged profile.

---

### Spawn Bridge
----
RID: `req-boot-spawn-bridge`  

Status: `Implemented`

Trace: `non-python` — scripts/spawn-session.sh

The dev spawn flow stands instances up through the bootloader, so dev and customer standup share one path.

#### Implementation

- `scripts/spawn-session.sh` invokes the bootloader (`manage.py boot --profile <id>`) instead of hand-running `import_plugin_grift`, `fire_boot_collectors`, and `createsuperuser` as separate ad hoc steps.
- The de-facto spawn ordering becomes the bootloader's declared phases; the bash script keeps only its dev-host concerns (worktree, ports, `.env.local`, secrets bind-mount, credentials file).
- The spawn-created `admin` superuser joining `tap_admin` (`req-tap-auth-local-5`) runs through the bootloader's identity/auth path, not a separate shell step.
- Migrations remain in the container entrypoint and run before the bootloader (precondition, not a boot phase).
- Dev and customer standup exercising the same bootloader is the mechanism that keeps boot dog-fooded before any customer relies on it.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-spawn-bridge-1 | Spawn Calls Bootloader | Proposed | `spawn-session.sh` stands up via the bootloader, not ad hoc management commands. | |
| req-boot-spawn-bridge-2 | One Standup Path | Proposed | Dev and customer standup use the same bootloader path. | |
| req-boot-spawn-bridge-3 | Admin Bridge Through Boot | Proposed | The `admin` → `tap_admin` bridge runs through boot, not a separate shell step. | |

---

### Boot Logging
----
RID: `req-boot-report`  

Status: `Implemented`

Boot logs what it did. A durable boot-report artifact is deferred.

#### Implementation

- The bootloader logs each section/step action — added / updated / synced / fired / skipped — using the standard TAP logging conventions (`spec-tap-logging.md`, site-token discipline).
- **v0 honest scope:** the `tap_bootloader` actor is bound (`acting_as`) only around the **population** phase, so population log lines — and Flaws emitted there (`spec-tap-flaw-v0.md`) — are attributed to it without extra plumbing. The **auth/bootstrap** phase runs *before* the actor exists (v0 mints `tap_bootloader` inside `sync_auth`, the chicken-and-egg the phase order notes), so its log lines are **not** actor-attributed — there is no actor yet to attribute them to. Full-phase attribution (one actor as writer, authorization subject, and log attribution at once) is the **future** shape that arrives with the `bootstrap` pre-phase resolving the actor first (`req-boot-phases`); v0 does not and cannot claim it for auth/bootstrap logs.
- Secret values are redacted in all boot logs (`req-boot-secrets`).
- Logging is the v1 record of a boot; the durable per-run boot record is now specified as `req-boot-obs-record` (`spec-tap-boot-observability.md`, file-based v0); the grid-node/queryable representation stays backlog.
- Under failure, logs name the failed section/step and reason so an unattended caller can diagnose and re-run.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-report-1 | Actions Logged | Proposed | Each boot action is logged with the standard conventions. | |
| req-boot-report-2 | Secrets Redacted | Proposed | Boot logs never contain secret values. | |

### Standup Abort Signal
----
RID: `req-boot-abort-signal`

Status: `Implemented`

Boot standup is the **first consumer** of the app-wide `ABORT` logging signal (`req-tap-logging-abort-signal`, [spec-tap-logging.md](spec-tap-logging.md)). This requirement is that consumption, not a competing standard: the standup pipeline (`docker/entrypoint.sh` → `tap.preboot` → `migrate` → `manage.py boot`) emits an `ABORT` record on any **fatal, unrecoverable** failure, so a watcher reacts the instant it happens instead of inferring failure from an *absence* (a readiness probe that never goes green).

**As built (2026-07-03).** The Python fatal exits emit via `tap.logging.abort(logger, domain, reason)`: `tap.preboot` (`domain=preboot`, replacing the old `[8ed8]` string) and the `manage.py boot` command's `BootError`/`AuthSyncError`/profile-load handlers (`domain=boot`, replacing `[916b]`/`[f750]`). The entrypoint's bash-driven steps emit the same sentinel via an `emit_abort` shell helper on `createcachetable`/`migrate` failure (`domain=migrate`) — `migrate` being where a core→plugin-dep import leak (`req-dev-validation-lean-boot`) actually crashes, since it runs `django.setup()`. `scripts/spawn-session.sh` Step 5 tails the web log for the rendered `TAP-ABORT:` line **and** checks the container state (`exited`/`dead`/`restarting`), fast-failing on either — so a fatal standup reds in seconds with its reason instead of at the timeout. `scripts/gate-lean` inherits it (it drives the same spawn). Health failures are already fast-failed by the post-readiness Step 6.5 health gate, so they need no readiness-loop emit.

**The problem it solves.** Today a fatal standup failure is announced by inconsistent, human-only strings — `docker/entrypoint.sh` prints `FATAL: pre-boot stage failed …` to stderr, `tap.preboot` logs `[8ed8] pre-boot ABORT: …`, `tap_boot.orchestrator` logs `[ac13] boot population aborting …` — with no common signal. So `scripts/spawn-session.sh` Step 5 (and `scripts/gate-lean`) can only poll "is runserver listening?" and, when the answer is permanently *no* (the entrypoint `exit 1`'d, or `runserver` is crash-looping on a `ModuleNotFoundError`), they wait out the full **300s readiness timeout** before failing. The failure is caught (RED) but slowly — see `req-dev-validation-lean-boot` Future.

**The signal (owned by the logging spec).** Each fatal standup path emits one `ABORT` record via `tap.logging.abort(logger, domain, reason)` — `domain` ∈ `preboot | migrate | boot | health` — replacing the ad-hoc `FATAL:` / `ABORT` strings. It is a structured record (`message_code = ABORT`, `message_data = {domain, reason}`), **not** an in-band string; the `console` handler renders it as the greppable `TAP-ABORT: <domain>: <reason>` line every shell watcher already tails, and the JSON sink emits the field. The descriptive detail still logs through the normal path; the `ABORT` record is the terminal signal, once, before non-zero exit.

**Consumers.** `spawn-session.sh` Step 5 tails the web log during its readiness wait and **fast-fails** on the rendered `TAP-ABORT:` line (or on the `web` container having exited) — surfacing the reason immediately instead of at the timeout. `scripts/gate-lean` inherits that fast-fail transitively (it drives the same spawn). CI and the `/diagnose-failed-session-spawn` skill key off the same signal (`message_code == ABORT` in JSON, the sentinel in text).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-abort-signal-1 | Emits the ABORT signal | Implemented | Every fatal standup failure emits one `ABORT` record (`req-tap-logging-abort-signal`) via `tap.logging.abort(...)` (Python) or `emit_abort` (entrypoint bash), before non-zero exit — not an ad-hoc string. | Replaces the `FATAL:` / `[8ed8]` / `[916b]` / `[f750]` strings with the reserved signal; the descriptive log line stays. |
| req-boot-abort-signal-2 | Readiness-phase stages covered | Implemented | The readiness-phase fatal stages — preboot, migrate (incl. createcachetable), boot — each emit it with the right `domain`. Health failures are caught by the post-readiness Step 6.5 health gate, so they need no readiness-loop emit. | The stages that would otherwise hang the readiness poll. |
| req-boot-abort-signal-3 | Watchers fast-fail | Implemented | `spawn-session.sh` (and thus `gate-lean`) abort within seconds of the rendered sentinel — or of the container exiting/restarting — not at the readiness timeout. | Closes the 300s-timeout latency in `req-dev-validation-lean-boot`. |
| req-boot-abort-signal-4 | Reason preserved | Implemented | The `reason` is surfaced in the fast-fail message and the full log context stays in `scripts/dc logs web`, not swallowed. | Feeds `spec-dev-multisession-diagnose.md`. |

---

## Suggested Implementation Sequence (v0 minimal)

All in the new `tap_boot` app; domain apps only gain/expose callable ops.

1. Create the `tap_boot` app; add it **first** in `INSTALLED_APPS`. Add `manage.py boot --profile <name> [--allow-empty]` + a small boot context (resolve `tap_bootloader`, one `acting_as` around population).
2. Profile load: `--profile` > `TAP_BOOT_PROFILE`; load `boot/<id>.json` (reuse the existing loader/shape); deploy requires a profile (`req-boot-profile`).
3. `auth` phase: call `tap_auth.sync_auth()`; resolve `tap_bootloader`; call a new `tap_auth.ensure_initial_admin()` (add/update-only, joins `tap_admin` — absorbs spawn's `createsuperuser` + group-join; `req-tap-auth-boot` step 4).
4. `population` phase (under `acting_as(tap_bootloader)`): seed plugins (the `import_plugin_grift` path), `reconcile_collector_nodes()`, then fire collectors via a new callable `fire_boot_collectors_from_profile()` extracted from the command. Unknown plugin/collector key fails loud first (`req-boot-population`).
5. Bridge `spawn-session.sh`: replace steps 5.9 / 6 / 6.1 / 6.5 + the `tap_admin` group-join with one `manage.py boot --profile "$TAP_BOOT_PROFILE"` (passing the `DJANGO_SUPERUSER_*` env it already resolves). Keep worktree / ports / `.env.local` / secrets-mount / password / `.dev-credentials`.
6. Tests + status flips: fresh-DB `boot --profile samsite` reaches the same end-state as the bash spawn; bridge runs green. Flip the v0 reqs `Proposed → Implemented`; leave `req-boot-sections` / `req-boot-validate` (OIDC-driven) and `req-boot-identity` (backlog) `Proposed`.

Deferred (build when the demand signal arrives, not before): the section-handler framework + two-layer validation (`req-boot-sections` / `req-boot-validate`, first consumer = authN Google OIDC config); the keystone fallback (`req-boot-identity`); `--dry-run`/`plan`; the formal idempotency contract; the durable boot report.

## Backlog

Deferred out of the v0 minimal path (see [v0 Scope](#v0-scope-minimal-useful)), to be built when their demand signal arrives:

- **App-registered section handlers + registry + per-section schema composition (`req-boot-sections`), two-layer validate-before-apply + `--dry-run` (`req-boot-validate`)** — first consumer is the authN Google OIDC provider configuration (`req-tap-auth-providers`); built then, so the real config defines the section/schema shape.
- **Instance keystone fallback (`req-boot-identity`)** — generate-if-absent + the profile envelope `title`/`description`; not critical path.
- **Formal idempotency convergence contract + tests (`req-boot-idempotent`)** — v0 relies on op-level idempotency.

Longer-horizon:

- Profile generator helper (CLI or otherwise) that *produces* a boot profile — authoring is separate from applying; this would be a convenience, not a requirement.
- Plugin-owned collector-firing hooks (resolve the `req-boot-population` open seam once samsite teaches us).
- Plugin dependency-graph resolution (v1 relies on declared order; a real DAG is deferred).
- **Parallel collector execution.** v0 fires `fire-collector` steps strictly serially, each awaited to terminal before the next (`req-boot-population-1`), because some collectors depend on earlier ones' grid state (samsite-compliance reads boto3's `aws_account` nodes and github_core's `github_workflow` nodes). But independent collectors — e.g. the FedRAMP KSI catalog pull — need not block the others, so a future population could run non-dependent steps concurrently (a parallel/concurrent group, or DAG-derived parallelism once dependency resolution exists) while preserving declared ordering for the dependent edges. Deferred to the "make it fast" performance phase, well after functional completeness; v0's serial-and-correct default stands until then.
- Durable, queryable boot-report **grid node/model** (v1 logs only). The file-based per-run record is now `req-boot-obs-record` (`spec-tap-boot-observability.md`); this backlog item is the grid projection of it.
- **Periodic / scheduled database snapshots** — built on the `req-boot-snapshot` callable primitive (take → verify → name in report), plus retention/rotation; runs concurrent/online against a live DB (the opposite of the serial standup snapshot). The primitive is shaped for this in the plugin refactor; the scheduler is not built then.
- **Copy-on-write volume snapshots** — the `req-boot-snapshot` scale upgrade path (ZFS/LVM/cloud-volume), if/when `pg_dump` latency or DB size demands it.
- Profile inheritance / composition (multiple profiles, overlays, base+override).
- Satellite / headless boot variants (where no human admin is expected; intersects `req-tap-auth-boot` relaxations).
- Standalone (non-boot-embedded) config source for sections (intersects the secondary non-boot config-source item in `spec-tap-auth-v0.md`'s Backlog).

## Status Vocabulary

| Status States |  |
| --- | --- |
| Proposed | Requirement has been designed but not yet accepted for implementation. |
| Approved for Development | Requirement is accepted and ready to be implemented. |
| In Development | Actively being worked on. |
| Implemented | Has been written. |
| Verified | Has met the acceptance criteria. |
| Refactoring | In the process of being re-worked. |
| Deprecating | In the process of being deprecated. |
| Deprecated | No longer part of the current architecture. |
