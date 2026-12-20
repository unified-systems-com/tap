# Development Validation

## Philosophy

For the current solo dog-food window (one developer, running real security assessments from the system on a laptop, through roughly mid-2026), the developer's own usage *is* the de facto whole-system integration suite. That is why the Steady-Queue-class transaction-visibility bug was caught at all — not by a test, but by the system being used. The automated validation gate's job is therefore deliberately narrow: catch what hands-on usage *cannot* — a cold boot from zero, the spawn-off-`main` path, and a capability that has gone "cold" (built but no longer exercised in the daily loop) — in the window between the moments the developer would otherwise notice. Its primary purpose is protecting the multi-session workflow: a rotted or broken `main` silently poisons every session spawned from it.

This spec is the **center of gravity for validation tracking**. It owns the cross-cutting pre-push gate and an authoritative **Validation Map**; it *references* the leaf validation surfaces (spawn-env smoke, teardown, the log-site scanner, the task-backend async-delivery tiers) rather than re-specifying them. As environments multiply, stage-validation and prod-validation become additive: new Map rows and sibling specs under this index, not divergent reinventions.

The discipline running through every requirement here is honest coverage accounting, adopted from the false-confidence failure mode named in `docs/aar/2026-05-16-aws-collector-sprint-sprawl.md` §4 and `spec-tap-cares-task-backend.md`: **a requirement whose only guard is a one-time manual check or "the suite still passes" is effectively unguarded, and MUST be labeled CI-unguarded — by design, not by oversight.** "Green" is only meaningful if known-broken is enumerated in the repository and never in a human's memory.

## Goals

|   |   |  |
| :---: | --- | --- |
| 1. | Honest Validation Map | One authoritative inventory of every validation surface, what it proves, when it runs, and its honest guard status. |
| 2. | Cold-Path Coverage | The gate asserts what dog-fooding structurally cannot: cold boot, spawn-off-`main`, and cold flows. |
| 3. | Binary Gate | Green means green. Known-broken is enumerated in-repo with per-entry justification and ratchets toward zero. |
| 4. | Pre-Push Enforcement | The promote path runs the gate and refuses to advance `origin/main` on red. |
| 5. | Additive Future | Stage- and prod-validation slot in as new Map rows + sibling specs, never as parallel reinventions. |

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-dev-validation-map | [Validation Map](#validation-map) | Implemented | The spine: authoritative inventory of every validation surface |
| req-dev-validation-smoke-gate | [Cold-Boot Smoke Gate](#cold-boot-smoke-gate) | Implemented | Ordered cold-boot-one-cycle, halt-on-failure (`manage.py cold_boot_gate` / `scripts/gate`). Since 2026-08-10 a REQUIRED CI job (`product-lines.yml` `cold-boot`) — no boot authority exists only on a laptop; the promote's local run is optional fast feedback (`TAP_PROMOTE_LOCAL_BOOT_GATES=1`, or automatic when the server gate is inactive). |
| req-dev-validation-real-backend | [Real-Backend Fidelity](#real-backend-fidelity) | Implemented | Gate runs the real task backend, never `ImmediateBackend` |
| req-dev-validation-lean-boot | [Lean-Boot Independence Gate](#lean-boot-independence-gate) | Implemented | Fresh, isolated, lean-installed stack boots `core`; catches core→plugin-dep import leakage (`scripts/gate-lean`). Since 2026-08-10 a REQUIRED CI job (`product-lines.yml` `lean-boot`); local run optional (`TAP_PROMOTE_LOCAL_BOOT_GATES=1`, or automatic when the server gate is inactive). |
| req-dev-validation-api-fuzz | [Live-API Property Fuzz](#live-api-property-fuzz) | Implemented | schemathesis over the live Ninja OpenAPI schema (one reusable `api-fuzz.yml`, two callers): a REQUIRED promote gate (deterministic pinned seed, findings fail) + a nightly random-seed exploration lane (`api-fuzz-nightly.yml`, off the promote path; a finding reds the run, read on the double-tap landing page from the collected `github_actions_run`s); viewer-role differential is the open tail |
| req-dev-validation-canary-tier | [Canary Test Tier](#canary-test-tier) | Proposed | `-m smoke` blast-radius subset; does not substitute for the gate |
| req-dev-validation-known-broken | [Known-Broken Manifest](#known-broken-manifest) | Implemented | In-repo, ratchets down; named here as the house convention |
| req-dev-validation-collection-complete | [Collection Completeness](#collection-completeness) | Implemented | Every test file on disk is collected by the gate run; discovery not an allow-list; validates the validator |
| req-dev-validation-baseline-vocabulary | [Baseline Fixture Vocabulary](#baseline-fixture-vocabulary) | Implemented | Core tests build fixtures from a declared set of plugin-supplied node/edge vocabularies; a stack lacking them cannot exercise the grid spine and fails loudly rather than erroring file-by-file or skipping green |
| req-dev-validation-promote-hook | [Promote-Path Enforcement](#promote-path-enforcement) | Implemented | Reciprocal of `req-dev-multisession-promote-gate` |
| req-dev-validation-ratchet-harness | [Reusable Ratchet Harness](#reusable-ratchet-harness) | Implemented | `tap/ratchet.py` + `tap.guards` harness; every bespoke ratchet migrated onto it (provenance-schema sub-req deferred as YAGNI) |
| req-dev-validation-baseline-owner | [Baseline Ownership](#baseline-ownership) | Implemented | Every ratchet baseline names the open issue that owns its frozen violations, per entry or file-wide, declared explicitly. A per-commit guard checks the citation is there and well formed. A nightly checks the issue is still open. Ruling Q126c (2026-12-19, tap#2070) |
| req-dev-validation-mypy-ratchet | [Static Typing Ratchet](#static-typing-ratchet) | Implemented | `mypy .` strict-mode error set frozen per file+error-code and ratcheting down; blocks new errors. Install-aware (filters to core + installed-plugin rows on both sides — see [spec-tap-plugin-validation-distribution.md](spec-tap-plugin-validation-distribution.md)) |
| req-dev-validation-suite-tiers | [Suite Tiering & Performance](#suite-tiering--performance) | Partially Implemented | xdist full + `--fast` lanes built (`scripts/test`); relevance-gated Gryphon-corpus selection built (coarse affected lane for the one dominant-cost corpus); profiled `slow` designations + full test-impact analysis + per-profile fast lane still to build (coupled to the streamlined boot profiles) |
| req-dev-validation-product-line-lanes | [Per-Product-Line CI Lanes](#per-product-line-ci-lanes) | Implemented | Validate each product line (a plugin-pack + boot profile) on its own free GitHub-hosted runner, in parallel across lines — parallelism along the product axis, not arbitrary shards. The `core_ci` line is the one line in tap's PR checks and the promote gate; the union PR line was eliminated (tap#369), the `samsite` product line left with tap#638, and the plugin union itself was retired with tap#638 — plugins are proven by their own repositories' nightlies against core `main`, products in their own repositories' CI. Ran on AWS CodeBuild 2026-07-08 → 2026-08-10, retired by the measured free-runner consolidation (identical job ~9 min; in-account-IAM rationale lapsed with the public plugin repos). |
| req-dev-validation-meta-integrity | [Guard-System Meta-Integrity](#guard-system-meta-integrity) | Partially Implemented | The gates must resist being disabled by a code push (who guards the guards). The enforcement *machinery* — harness, scanner engines, ratchet core, the runner + honesty meta-tests, CI/gate config, and the allowlists/vocabularies embedded in guards — is **review-always**; only a ratchet baseline *shrinking* and *coverage-adding* changes are self-safe directions. The real trust anchor is **out-of-band** (branch protection + required check + `CODEOWNERS`), because no in-repo check can protect itself; the in-repo layer makes tampering loud, the platform layer makes it blocked. Built: the in-repo loud layer (`-3`, guard-integrity guard) and the `CODEOWNERS` file; pending: the branch-protection settings (`-2`) that make `CODEOWNERS` bite. |

Leaf surfaces referenced by the Map are owned elsewhere: spawn-env smoke in [spec-dev-multisession-smoketest.md](spec-dev-multisession-smoketest.md), teardown in [spec-dev-multisession-teardown.md](spec-dev-multisession-teardown.md), the log-site scanner in [spec-tap-logging.md](spec-tap-logging.md), and the async-delivery tiers in [spec-tap-cares-task-backend.md](../tap_cares/specs/spec-tap-cares-task-backend.md) (`req-tap-cares-task-backend-backlog-2`). This spec does not re-specify them.

Keeping the validation authority itself **plugin-agnostic** — so evicting a plugin lifts its guards, ratchet-baseline rows, and declared Map surfaces out cleanly rather than stranding central references — is specified in [spec-tap-plugin-validation-distribution.md](spec-tap-plugin-validation-distribution.md). The install-aware ratchet filtering it defines (a plugin-spanning ratchet compares core + installed-plugin rows only) is what lets a focused local stack run the mypy ratchet and the profile-resolution guard green while this lane owns full-set truth.

### Validation Map
----
RID: `req-dev-validation-map`

Status: `Implemented`

The Validation Map is the spine of this spec and the single authoritative inventory of every validation surface in TAP. A surface that is not in the Map is, by definition, unaccounted-for. The Map is **generated from the code**, not hand-maintained: a guarded surface earns its row by being a discovered `Guard` (`tap.guards`), and a non-guard surface (a behavioral suite, a gate step, a manual/deferred procedure) earns its row from `tap.guards.surfaces.DECLARED_SURFACES`. Adding a validation surface therefore means adding its guard or its declared-surface entry — each carrying a requirement `rid` that is machine-checked to resolve — and regenerating; that addition is the reviewable decision. The Map records, per surface, its cadence and its honest guard status using the vocabulary below — including surfaces that are deliberately manual or deferred, so the validation posture and every gap are visible in one place rather than implied behind green checkmarks.

#### Guard-status vocabulary

- **CI-guarded** — failure is caught automatically by a committed test/gate that runs without human initiative (e.g. `pytest`).
- **Gate-guarded** — caught automatically by the pre-push gate ([Cold-Boot Smoke Gate](#cold-boot-smoke-gate)) before `origin/main` advances.
- **Manual (CI-unguarded by design)** — verified only when a human runs a documented procedure; labeled as such deliberately, not by oversight.
- **Named, deferred** — a known gap with an owning spec/backlog entry and a deferral trigger; not yet guarded.

#### The Map

The inventory below is **generated** from the code — the discovered `Guard`
classes (`tap.guards`) plus the declared non-guard surfaces
(`tap.guards.surfaces.DECLARED_SURFACES`) — by `manage.py guards --sync-map`, and
a meta-test (`test_spec_map_in_sync`) fails if this block drifts from that output.
So the guarded rows can never fall out of step with the guards that enforce them,
and every row's Requirement is machine-checked to resolve to a real requirement
(`test_guard_rid_resolves` / `test_declared_surface_rid_resolves`). Edit a guard or
`DECLARED_SURFACES`, then run `manage.py guards --sync-map`; do not hand-edit the
block. Rich per-surface rationale lives in each owning spec and in each guard's
`description` (`manage.py guards`), not duplicated here (`req-dev-validation-map-4`).

**A validation surface is not only a static check.** `req-dev-validation-map-1` says *every*
surface has a row, and that includes the **boot preflights** — the fail-closed checks a boot
runs on itself before it mutates anything (declared population secrets, collector liveness,
declared install credentials, the boot record's own presence). They enforce a class of failure
out of the system exactly as a guard or a gate does; the difference is only cadence (per-boot /
per-spawn rather than per-commit), which the row states. They were absent until 2026-08-27 —
a Map showing only guards and CI lanes implied that class was unguarded, and the
install-credential preflight got built precisely because that half had no enforcement at all.
The rule going forward: if it fails closed and keeps a defect class out, it earns a row,
whatever stage it runs in.

<!-- BEGIN GENERATED MAP — manage.py guards --sync-map -->

| Surface | Requirement | Cadence | Status | Enforced by |
| --- | --- | --- | --- | --- |
| `record_*` site tokens | `req-tap-cares-collector-job-model-15` | Per-commit (`pytest`) | CI-guarded | `tap_cares.guards.record_site` (via `tap/tests/test_guards.py`) |
| AI review (Unified AI Review harness) | `req-cicd-ai-review-ensemble` | Per-PR (advisory comment on every PR incl. forks) | Advisory (non-blocking by design — Phase 1 of req-cicd-ai-review-graduation) | `.github/workflows/ai-review-capture.yml` + `.github/workflows/ai-review.yml` shims → SHA-pinned `unified-ai-review` reusable workflows |
| architecture.md fitness | `req-docs-architecture-fitness` | Per-commit (`pytest`) | CI-guarded | `tap.guards.architecture_doc` (via `tap/tests/test_guards.py`) |
| Assembled-instance health | `req-tap-health-exposure` | Per-commit (`pytest`) + per-spawn (`manage.py health --set readiness` gate) + per-120s in-container (the image's `HEALTHCHECK`, req-tap-health-exposure-6) | Partially guarded — CI-guarded units + per-spawn exec gate; full live cold-boot run Named, deferred. The container `HEALTHCHECK`'s DECLARATION is CI-guarded; its runtime behaviour (reaching `healthy` without flapping, flipping `unhealthy` on a stopped database) is NOT OBSERVED — it needs a built image and a live stack | `tap_health/tests/` + `spawn-session.sh` health gate + `tap/tests/test_container_healthcheck.py` (the `HEALTHCHECK` instruction's argv, parsed by the health command's own parser); folds into the cold-boot cycle |
| Async-delivery — tier 1 (transactional integrity) | `req-tap-cares-task-backend-transactional-integrity-1` | Per-commit (`pytest`) | CI-guarded | `tap_cares` `TestTransactionalIntegrity` |
| Async-delivery — tiers 2–3 (worker/queue/lifecycle) | `req-tap-cares-task-backend-backlog-2` | Deferred | Named, deferred | backlog — no fork/queue/lifecycle harness yet |
| Attestation preconditions (push-to-registry has credentials in its job) | `req-cicd-sbom-4` | Per-commit (`pytest`) | CI-guarded | `tap/tests/test_attest_preconditions.py` — static over `.github/workflows/*.yml`, because `publish-images` runs only on push to main, so PR CI cannot exercise the attest steps (tap#543: the signing split left the registry login in the job it split from and shipped green). |
| Authz coverage | `req-tap-auth-policy-9` | Per-commit (`pytest`) | CI-guarded | `tap.guards.authz` (via `tap/tests/test_guards.py`) |
| Baseline fixture vocabulary present for core runs | `req-dev-validation-baseline-vocabulary` | Per-commit (`pytest`, collection time) | CI-guarded | `tap.pytest_harness.pytest_collection_modifyitems` (fail-closed `UsageError` when a core run lacks `tap.plugin_testing.BASELINE_PLUGIN_SLUGS`); unit-guarded by `tap/tests/test_baseline_vocabulary.py` |
| BOM inputs declared once (`tap/bom_inputs.py`): change-tier derives from it | `req-dev-validation-product-line-lanes-9` | CI (every PR: `scripts/change-tier` classifies the diff through `tap.bom_inputs --classify`) + pytest guard | Guarded — `BOM_INPUTS` names every input that moves the booted artifact (records, uv.lock, pyproject, the image, compose, .env, the install code, a record's editable path); `tap/tests/test_bom_inputs.py` proves each declared input classifies `boot` (drop-one), that the boot's read set is declared, and that no workflow restores a uv cache across runs (tap#933; the old key hashed only `RESOLUTION_INPUTS`, which leaves out the image) | `tap/bom_inputs.py`; `scripts/change-tier`; `tap/tests/test_bom_inputs.py`; `tap/tests/test_change_tier.py` |
| Boot gate — file store volume, initialisation and recovery | `req-tap-files-mount-gate` | Per-boot (`manage.py boot`, the `files` phase directly after `plugin_data`) + per-commit (`pytest`) | Gate-guarded (fail-closed) — a configured store root must pass the shared mount test and hold either nothing or this store's own OCFL storage root; an empty root is initialised and every object recovered. Live wherever the compose files set TAP_FILES_ROOT (req-tap-files-root-2); an independent OCFL validator is Backlog (req-tap-files-ocfl-validation) | `tap_boot/orchestrator.py::_phase_files` → `tap_files/boot.py::run_gate`, deciding with `tap/volume_mount.py::check_volume`; `tap_files/tests/test_store.py` |
| Boot gate — plugin data volume and directories | `req-tap-plugin-datadir-mount-gate` | Per-boot (`manage.py boot`, the `plugin_data` phase directly after `posture`) + per-commit (`pytest`) | Gate-guarded (fail-closed) — a configured volume must pass the shared mount test (exists, not a link, on a different device from /, a real write); a "state" declaration with no volume aborts naming the plugin; an executes declaration must run a probe script. CI exercises it insofar as it boots with the compose volume; the noexec case is tested through a seam, not a real noexec mount | `tap_boot/orchestrator.py::_phase_plugin_data` → `tap_plugins.datadir.run_gate`, deciding with `tap/volume_mount.py::check_volume`; `tap_plugins/tests/test_plugin_data_directory.py` |
| Boot preflight — collector credential liveness (live self-test) | `req-boot-obs-preflight` | Per-boot (`manage.py boot`, after the offline lane, before population mutates) | Gate-guarded (fail-closed) — batch verdict; splits absent-secret (provisioning) from dead-credential (liveness), the distinction the self-test alone conflates | `tap_boot/orchestrator.py` preflight batch (collector self-tests); failing checks recorded per collector in the boot record |
| Boot preflight — declared install credentials (offline, enumerate-first) | `req-tap-plugin-arch-source-secret` | Per-boot (pre-boot, head of the install stage) + per-spawn (host-side, `spawn-session.sh` Step 2.9b and the `--dev-plugins` derivation) | Gate-guarded (fail-closed) — every declared credential checked in ONE verdict before the first install or clone; checks BOTH resolver rules (filename for host tools, `scope`/`key` identity for the container) so a store that satisfies one and not the other fails host-side instead of aborting pre-boot minutes later | `tap/install_credentials.py` (the one derivation, stdlib-only/host-runnable), called by `tap/preboot.py::_install_plugins`, `tap/dev_workspace.py`, and `spawn-session.sh` (exit 3); `tap/tests/test_install_credentials.py` + the ordering tests in `test_preboot.py`/`test_dev_workspace.py` |
| Boot preflight — declared population secrets (offline) | `req-boot-required-secrets` | Per-boot (`manage.py boot`, before any population step) + author-time (offline-checkable from profile + envelopes) | Gate-guarded (fail-closed) — presence + kind for every entry an enabled step consumes; abort names `scope:key` + expected kind, never a value | `tap_boot/orchestrator.py::_preflight_required_secrets` (verdict persisted to the boot record's `abort.missing_secrets`); profile-level coherence rules in `tap_boot/profile.py`; `tap_boot/tests/` + the `/provision-secrets` skill as the named operator consumer |
| Boot-profile preflight (record present before any container work) | `req-boot-bootstrap-samsite-rehome` | Per-spawn (host-side, `spawn-session.sh` Step 2.9) + per-boot (container-side readers) | Gate-guarded (fail-closed) — a rehomed/absent profile fails in <1s naming the available ids and the pointer form, instead of a crash-looping entrypoint after the image pull | `tap/boot_naming.py::profile_not_found_message` (the one Python home, raised by both container-side readers) + its shell twin in `spawn-session.sh` Step 2.9 |
| Canary tier | `req-dev-validation-canary-tier` | Pre-push + per-commit | Gate-guarded *(target)* — Named, deferred until implemented | blast-radius subset (target); not yet built |
| Cold-boot system cycle | `req-dev-validation-smoke-gate` | CI (`product-lines.yml` `cold-boot` job boots `core_ci` on the `full` and `boot` tiers, REQUIRED via `gate`; tier-gated — docs/specs-tier diffs skip it, req-dev-validation-product-line-lanes-7) + optional local pre-push (`TAP_PROMOTE_LOCAL_BOOT_GATES=1`; automatic when the server gate is inactive) | Gate-guarded | `tap_boot/management/commands/cold_boot_gate.py` |
| Collection completeness | `req-dev-validation-collection-complete` | Per-commit (`pytest`) | CI-guarded | `tap.guards.collection_addopts`, `tap.guards.collection_completeness` (via `tap/tests/test_guards.py`) |
| Configuration seeds and schedule targets | `req-tap-cares-runconfig-seed-guard` | Per-commit (`pytest`) | CI-guarded | `tap_cares.guards.schedule_grift` (via `tap/tests/test_guards.py`) |
| Copied-image SBOM facts derived from the Dockerfile pin | `req-cicd-sbom-3` | Per-commit (`pytest`) + per-publish (publish-images `sbom` job, before `attest-sbom`) | CI-guarded | `scripts/sbom/generate.py` `derive_copied_image_facts` — a copied-image component's version, source ref and purl are joined from the `COPY --from` pin that lands its path, and the JSON Schema plus the generator both refuse an entry that authors one of them (`tap/tests/test_sbom_generate.py`). Sits BESIDE the COPY --from reconciliation row, which checks paths only: for four uv releases that gate was cited as keeping the SBOM honest about versions, which it never was (tap#225) |
| Core PR lane: core + the fixture plugins (`core_ci`) | `req-dev-validation-product-line-lanes-8` | CI (every PR, `product-lines.yml` `line` → `core-ci.yml` — THE PR gate since the union PR line was eliminated, tap#369/#374; REQUIRED via `gate`) | Gate-guarded — boots `boot/core_ci.boot.json` (grid_fixtures, gryphon_playground, validation_sample — fixtures only since tap#638) and runs the core suite + the plugin contract suite, with the Gryphon corpus `--require`d to execute; bounded by `tap/tests/test_core_ci_profile.py` (exactly the fixture plugins; a non-empty population seeding a fixture that declares GRIFT). Runs through `tap.lane_run`: the core walk and each installed plugin's suite as separate owners, membership from the boot record, per-owner execution in the job summary (tap#369) | `.github/workflows/core-ci.yml` `line`, called by `product-lines.yml` `line`; `tap/tests/test_core_ci_profile.py` |
| Coverage-disposition integrity | `req-tap-traceability-disposition` | Per-commit (`pytest`) | CI-guarded | `tap.guards.disposition_integrity` (via `tap/tests/test_guards.py`) |
| Credential pattern leak guard | `req-tap-cares-secrets-credential-patterns` | Per-commit (`pytest`) | CI-guarded | `tap.guards.secret_pattern` (via `tap/tests/test_guards.py`) |
| Credential-bind provenance | `req-tap-auth-credential-bind-provenance` | Per-commit (`pytest`) | CI-guarded | `tap_auth.guards.credential_bind` (via `tap/tests/test_guards.py`) |
| Crypto Bill-of-Materials (every provider, not just OpenSSL) | `req-fips-crypto-bom-ci` | Per-commit (`pytest`) | CI-guarded (fail-closed) | `tap.crypto_bom` (via `tap/tests/test_crypto_bom.py`): fingerprints every ELF artifact for crypto-provider signatures (Go/Rust `ring`/`aws-lc`/`libsodium`/bundled-OpenSSL/…) and fails on any provider not dispositioned VALIDATED / FIPS_MODE_UNVALIDATED_BUILD (the pin's derived state, D17) / out-of-boundary / unreached in `tap.crypto_providers` — catches the silent non-OpenSSL leak `tap.fips` cannot see (L17); scans the stack's installed environment (in CI, `core_ci`: core + the fixture plugins). A plugin's own providers are checked by its conformance (`req-fips-crypto-bom-conformance`) in its repository's CI |
| DCO sign-off trailers (both roads to main) | `req-cicd-dco-signoff` | Pre-push (`scripts/check-dco`, wired into `promote-to-main.sh`) + CI (`product-lines.yml` `dco` job) | Gate-guarded (enforcing since 2026-08-12, when CONTRIBUTING.md + DCO landed at the repo root as approved policy; server-required through the `gate` aggregator only since 2026-09-18 — before that the `dco` job went red and blocked nothing, tap#353) | `scripts/check-dco` (every non-merge commit added over origin/main carries `Signed-off-by`; the ONE exemption is a pull request whose AUTHENTICATED author is an approved bot identity — `scripts/pr_bot_identity.py`, never the commit's author string, which the committer sets, tap#335); the trailer itself is applied by `.githooks/prepare-commit-msg` |
| Declared out-of-band components scanned for vulnerabilities | `req-cicd-security-scanning-5` | Nightly (`grype-nightly.yml`, 09:30 UTC; its own lane since tap#296) | CI-guarded (report-only) | `scripts/sbom/declared_cdx.py` emits an identity-only CycloneDX per supplemental; Grype scans it, `scripts/sbom/sarif_locate.py` stamps every result with the declaring manifest line (an SBOM scan has no file, and Code Scanning rejects a location-less SARIF — tap#294; `tap/tests/test_sbom_sarif_locate.py`), and the SARIF lands in code scanning under `grype-declared-<image>`. Grype and not Trivy because Trivy matches on purl-in-a-known-ecosystem and ignores `cpe`, which is the only identifier a self-compiled tarball can carry (measured: 0 findings vs 46). Honest status: report-only and deliberately unwaived — a finding needs the provider triage (`req-fips-pin-currency-7`) before it means anything, and nothing yet routes a finding to a human who is not looking at the Security tab (tap#231) |
| Dev passkey import stays shell-only | `req-tap-auth-passkey-dev-bootstrap` | Per-commit (`pytest`) | CI-guarded | `tap_auth.guards.dev_passkey_import` (via `tap/tests/test_guards.py`) |
| Direct-write coverage | `req-tap-auth-policy-9` | Per-commit (`pytest`) | CI-guarded | `tap.guards.direct_write` (via `tap/tests/test_guards.py`) |
| Direct-write exemption freshness | `req-tap-auth-policy-9-unused-exemption` | Per-commit (`pytest`) | CI-guarded | `tap.guards.direct_write` (via `tap/tests/test_guards.py`) |
| Domain-article coverage | `req-domain-articles-coverage` | Per-commit (`pytest`) | CI-guarded | `tap.guards.domain_articles` (via `tap/tests/test_guards.py`) |
| Family-B public surface (pre-boot/boot) | `req-service-boundary-family-b-surface` | Per-commit (`pytest`) | CI-guarded | `tap.guards.public_surface` (via `tap/tests/test_guards.py`) |
| File and directory nodes written only by tap_files | `req-tap-files-node` | Per-commit (`pytest`) | CI-guarded | `tap_files.guards.files_internal_writers` (via `tap/tests/test_guards.py`) |
| File store backend reached only through its gateway | `req-tap-files-gateway` | Per-commit (`pytest`) | CI-guarded | `tap_files.guards.files_backend_reach` (via `tap/tests/test_guards.py`) |
| File store health probe | `req-tap-files-health` | Per-commit (`pytest`) + per-spawn and per-120s in-container (the readiness set it joins) | CI-guarded units; non-critical — unhealthy when an enabled root fails the mount test or is not this store's initialised root, or when the store is off and a plugin requires it; never for quarantine | `tap_files/health.py::probe_files`; `tap_files/tests/test_check.py` |
| File store report-only check | `req-tap-files-check` | On demand (`manage.py files check [--deep] [--json] [--strict]`, operator-run) + per-commit (`pytest`) | CI-guarded units (a seeded defect of every reported class); against a real store it runs only when an operator runs it — reports the store against itself and the grid, both directions, and the FILE_CONTENTS edges the grid cannot yet refuse (Issue# 1237 - tap); changes nothing | `tap_files/check.py::run_check`, `LocalBackend.survey`; `tap_files/tests/test_check.py` |
| File store root single source | `req-tap-files-root` | Per-commit (`pytest`) | CI-guarded | `tap_files.guards.files_root_resolution` (via `tap/tests/test_guards.py`) |
| FIPS mode enforcement (declared vs actual) | `req-cicd-base-image-lifecycle-6` | Per-boot (`docker/entrypoint.sh`) | Boot-gated (fail-closed) | `tap.fips` (`python -m tap.fips`): executes crypto and asserts a non-approved primitive is refused when TAP_FIPS_MODE=1 — proves the declared mode is enforced, never inspects files (D13/D15); TAP-ABORT on mismatch |
| FIPS provider source integrity (digest + signature, both images) | `req-cicd-supply-chain-provenance-3` | Per-image-build (`publish-images.yml` on main; local `scripts/dc build`) | CI-guarded (fail-closed at publish) | `docker/build-openssl-fips.sh`, run by the `ossl-builder` stage of BOTH shipped Dockerfiles: sha256 against the repo pin, then the detached PGP signature asserted to name the authorized PRIMARY fingerprint; the signature check runs unprivileged under `--no-new-privs` on read-only inputs and self-tests its own privilege drop. Honest scope: images build on main push, not on PRs, so a bad pin merges green and fails the PUBLISH — nothing ships, but the red arrives after the merge. #231 is the missing upstream-drift watch |
| FIPS validation claims derive from the pin | `req-fips-pin-currency-8` | Per-commit (`pytest`) | CI-guarded | `tap.guards.fips_claims` (via `tap/tests/test_guards.py`) |
| Git plugin pin integrity (author-time: tag names the pinned commit) | `req-boot-bootstrap-install-commit-pin` | Per-PR (product-lines `pins` job, clean checkout) + per-commit (`pytest`, the checker itself) | Gate-guarded (fail-closed; forge-not-observable fails too) — tap's own `boot/` only; plugin in-package records are covered at AUTHOR time by the row below (493-D, tap#514), which checks the pair is present and well-formed without asking the forge | `python3 -m tap.git_pin --check boot/*.boot.json` in `.github/workflows/product-lines.yml` `pins` (in `gate`'s needs); `tap/tests/test_git_pin.py` (checker logic; deliberately NOT a glob of `boot/` — the test lanes stage released plugin records there, which gain `commit` per tap#493 sub-issue C) |
| Git plugin pin presence in a plugin's own `ci` record (author-time) | `req-boot-bootstrap-install-commit-pin` | Per-plugin (`validate_plugin`, incl. `--strict` in the reusable plugin-repo conformance job) | Conformance-guarded (fail-closed) — closes the documented gap where a plugin's in-package record could pin a MUTABLE tag with no commit and pass every gate; pre-boot already reported this but `observe_continue` reports after the wrong code installed, which is detect-tier. Deliberately asks NO forge, so it runs offline and in a fork PR: it checks the pair is PRESENT and a 40-hex sha, while `tap.git_pin --check` remains the one surface that verifies the tag still NAMES that commit. The record's SELF entry, when its `rev` is a release tag, is exempt from presence, never from shape (a record in tag vX cannot carry the commit vX will name; Q62, tap#199) | `tap_plugins.validate.service._check_ci_record_content` (`ci-record` check) → `tap.git_pin.is_commit_sha` — the one sha validator, shared with `tap.plugin_release`; `tap_plugins/tests/test_validate_ci_record.py` covers missing, malformed, the self exemption (and that it is self-only), and a positive control that a non-git source is never asked for a commit |
| Git plugin tag drift at boot (moved/missing tag, unpinned entry) | `req-boot-bootstrap-install-commit-pin` | Per-boot (pre-boot install) + per-commit (`pytest`) | Boot-reported (observe-continue security Flaw; never blocks — the pinned commit is what installs) — unit-guarded | `tap/preboot.py` `_check_git_pin` → `tap.git_pin.check_pin`; `tap/tests/test_preboot_commit_pin.py` |
| GRIFT import known-answer corpus (the batch playground) | `req-grid-batch-corpus-runner` | Per-commit (`pytest`, `-m batch_corpus`; in the fast lane) | CI-guarded | `tap_grid/batch_corpus/` scenarios run by `tap_grid/tests/test_batch_corpus.py` through the public `grift_import` surface — three truths compared: persisted state (rows, versions, spine, dimensions, typed fields, edge endpoints), the API report (result shape, counts) and provenance (event deltas, batch attribution), symbolic ids, the tombstone invariant after every scenario; the checker proven against corrupted runs on every layer (`test_batch_corpus_checker.py`), the oracle against the registry and a wrong hand answer (`test_batch_corpus_oracle.py`), metamorphic invariance (`test_batch_corpus_metamorphic.py`), two-writer schedules with both invariants (`test_batch_corpus_concurrency.py`) |
| Gryphon read scope | `req-grid-traversal-exec-read-scope` | Per-commit (`pytest`) | CI-guarded | `tap_grid.guards.gryphon_read_scope` (via `tap/tests/test_guards.py`) |
| Guard-system integrity | `req-dev-validation-meta-integrity-3` | Per-commit (`pytest`) | CI-guarded | `tap.guards.guard_integrity` (via `tap/tests/test_guards.py`) |
| Image build context (.dockerignore) | `req-cicd-image-context-4` | Per-commit (`pytest`) | CI-guarded | `tap.guards.dockerignore` (via `tap/tests/test_guards.py`) |
| Implementation claim code staleness | `req-tap-traceability-code-staleness` | Per-commit (`pytest`) | CI-guarded | `tap.guards.implements_code_staleness` (via `tap/tests/test_guards.py`) |
| Implementation claim integrity | `req-tap-traceability-roles` | Per-commit (`pytest`) | CI-guarded | `tap.guards.implements_integrity` (via `tap/tests/test_guards.py`) |
| Implementation claim shape | `req-tap-traceability-claim` | Per-commit (`pytest`) | CI-guarded | `tap.guards.implements_shape` (via `tap/tests/test_guards.py`) |
| Implementation claim staleness | `req-tap-traceability-staleness` | Per-commit (`pytest`) | CI-guarded | `tap.guards.implements_staleness` (via `tap/tests/test_guards.py`) |
| Implementation claim uniqueness | `req-tap-traceability-uniqueness` | Per-commit (`pytest`) | CI-guarded | `tap.guards.implements_uniqueness` (via `tap/tests/test_guards.py`) |
| Issue-link trailers (both roads to main) | `req-cicd-issue-link` | Pre-push (`scripts/check-issue-link`, wired into `promote-to-main.sh`) + CI (`product-lines.yml` `dco` job) | Gate-guarded (enforcing from 2026-09-03, tap#327; server-required through the `gate` aggregator only since 2026-09-18 — before that the `dco` job went red and blocked nothing, tap#353) | `scripts/check-issue-link` (the range over origin/main carries a qualified `Closes:` / `Part-of:` / `No-issue:` trailer); `scripts/promote-pr-body` derives the PR body's `## Issues` lines from the same parser, so GitHub auto-links and auto-closes; the CI bot exemption is by authenticated PR identity from `tap/tap.pr-bots.json`, derived once in `scripts/pr_bot_identity.py` and shared with `scripts/check-dco` (`req-cicd-issue-link-6`) |
| JSON-file naming | `req-tap-json-naming` | Per-commit (`pytest`) | CI-guarded | `tap.guards.json_naming` (via `tap/tests/test_guards.py`) |
| Known-dupe group integrity | `req-tap-known-dupes` | Per-commit (`pytest`) | CI-guarded | `tap.guards.known_dupes` (via `tap/tests/test_guards.py`) |
| Lean-boot core independence (import-leakage class) | `req-dev-validation-lean-boot` | CI (`product-lines.yml` `lean-boot` job, REQUIRED via `gate`; tier-gated — docs/specs-tier diffs skip it, req-dev-validation-product-line-lanes-7) + optional local pre-push (`TAP_PROMOTE_LOCAL_BOOT_GATES=1`; automatic when the server gate is inactive) | Gate-guarded | `scripts/gate-lean` (isolated `tap_leanboot` stack, core-only venv; catches core→plugin-dep imports the full-venv cold-boot gate cannot) |
| Live-API property fuzz (schemathesis over the Ninja OpenAPI schema) | `req-dev-validation-api-fuzz` | CI (`product-lines.yml` `api-fuzz` job, REQUIRED via `gate`; dedicated `core_dev` stack; full-tier only) | Gate-guarded — in the `gate` aggregator's `needs` (2026-08-11); findings fail the step, verdict deterministic via a pinned `--seed` | schemathesis (pinned version + pinned seed, `uvx`, runner-side) against the live booted API — two passes, no-5xx + schema-conformance: unauthenticated (the auth wall must reject, never crash) and authenticated (in-job boot auth phase + minted DB session + CSRF pair, 200-canary fail-closed); the reusable `.github/workflows/api-fuzz.yml`, called in gate posture; viewer-role differential is the named next rung |
| Live-API property fuzz — nightly exploration (random seed) | `req-dev-validation-api-fuzz` | Nightly (`api-fuzz-nightly.yml`, cron `47 9 * * *` + `workflow_dispatch`) | Loud, off the promote path (since 2026-09-11; report-only before) — the same reusable `api-fuzz.yml` in exploration posture: random seed, deep example budget, `fail_on_findings: true` reds the run, which no gate consumes. The red is READ on the double-tap landing page, which renders every collected `github_core__github_actions_run` (event, conclusion, age) — a red nightly and a nightly that never ran are both visible there; nothing files an issue (operator ruling 2026-09-14, tap#439) | `.github/workflows/api-fuzz-nightly.yml` → `api-fuzz.yml` (seed empty/random, `max_examples: 200`) — discovers NEW bugs off the promote path so a fresh finding never blocks a merge; the triage steps live in the workflow file beside the flag: artifact → reproduce by seed → fix → bump the gate seed |
| Local-execution consent hash (known-dupe parity) | `req-tap-known-dupes` | Per-commit (`pytest`) | CI-guarded | `tap.guards.localexec_consent` (via `tap/tests/test_guards.py`) |
| Log-site tokens | `req-tap-logging-site-id-scanner` | Per-commit (`pytest`) | CI-guarded | `tap.guards.log_site_baseline`, `tap.guards.log_site_format`, `tap.guards.log_site_uniqueness` (via `tap/tests/test_guards.py`) |
| Migration completeness (`makemigrations --check`) | `req-dev-validation-smoke-gate` | Pre-push (`cold_boot_gate` step `schema:makemigrations`) | Gate-guarded | `cold_boot_gate` step `schema:makemigrations` |
| Model and spine version fingerprints | `req-grid-entity-model-version` | Per-commit (`pytest`) | CI-guarded | `tap.guards.model_version` (via `tap/tests/test_guards.py`) |
| Model versions applied by a migration | `req-grid-entity-model-version` | Per-commit (`pytest`) | CI-guarded | `tap.guards.model_version_applied` (via `tap/tests/test_guards.py`) |
| OpenSSL FIPS pin currency (upstream re-assertion) | `req-fips-pin-currency` | On demand (`scripts/verify-openssl-release`); scheduled run is OPEN | Manual (CI-unguarded by design, pending tap#231) | `scripts/verify-openssl-release`: re-checks the published sha256, the detached signature's presence, the signer's authorization AT THE RELEASE TAG, and that the committed key still exports the pinned primary — reading the pins FROM docker/build-openssl-fips.sh rather than restating them. Three-valued with distinct exit codes (0 holds / 1 changed / 2 NOT OBSERVABLE). Honest status: nothing runs it on a schedule, so the pins are only as current as the last manual run; CMVP certificate status is not observable at all. The bump path is the `bump-openssl-fips` skill |
| Out-of-band COPY --from reconciliation (declare or sbom-allow) | `req-cicd-sbom-12` | Per-commit (promote lane) | CI-guarded | `scripts/sbom/oob_detect.py --dockerfile` via `tap/tests/test_sbom_oob.py` (both shipped Dockerfiles vs their supplemental manifests) |
| Per-plugin crypto posture (conformance) | `req-fips-crypto-bom-conformance` | Per-plugin (`validate_plugin`; `--strict` in conformance CI) | Conformance-guarded (warn; strict→fail) | `tap_plugins.validate` `crypto-providers` check → `tap.crypto_bom.scan_plugin` (plugin tree + the installed files of its declared distributions) → `tap.crypto_bom.ci_record_verdict`: ONE verdict — the boot gate's classifier and waiver matching applied to the plugin's own `ci` record, so an unwaived non-validated provider (found, or declared with no observable artifact) warns here and fails `--strict` exactly where boot would TAP-ABORT; unobservable dependencies are named, never clean; the `fips-posture:` line feeds the CI summary (tap#377) |
| Per-plugin repo CI (reusable workflow) | `req-tap-plugin-extdev-repo-ci` | Per-push/PR in each plugin repo (thin caller → `workflow_call`) | CI-guarded, fail-closed since tap#365 (2026-09-09) — CONFORMANCE runs for all 16 plugin repos (structure + requires_tap floor, Django-free, ~15s) and REFUSES a plugin that ships no in-package `ci` boot record, so boot-and-test (the plugin's OWN shipped tests in a real stack, against core at the plugin's declared floor) can no longer be skipped by omission. Roll-out state: 1 of 16 repos ships the record (gryphon_playground); the rest are tap#365's per-repo PRs, red until they land. Measured 2026-08-27: gryphon_playground ships 248 tests and 5 had rotted against a deliberate core change with nothing to catch it | `.github/workflows/plugin-ci.yml` — `validate_plugin --strict` (its `ci-record` check fails closed) against core checked out at the SHA `tap.ci_harness` resolves from the plugin's requires_tap floor, plus the boot-and-test job (`pytest --pyargs tap_plugin.<slug>` in a real compose stack — the plugin's `ci_fast`-marked tests first, during the boot, then the suite under pytest-xdist on one cloned test-DB template (req-tap-plugin-extdev-repo-ci-14); zero executed tests is red; both SHAs and the count in the job summary) |
| Per-product-line CI lanes (free GitHub runners) | `req-dev-validation-product-line-lanes` | Pre-push (promote-triggered `core_ci`) + CI (every PR; tier-gated — docs-tier diffs skip the lane, specs-tier and up run `core_ci`, req-dev-validation-product-line-lanes-7) + Nightly against `main` (`schedule`, 08:23 UTC; a red `gate` files one owner issue, req-dev-validation-product-line-lanes-12) | Gate-guarded — `core_ci` is the one line and the promote gate; the union PR line was eliminated 2026-09-10 (tap#369: it walked the core tree and never the plugin suites), the `samsite` product line left 2026-09-25, and the union itself was retired with tap#638 (each plugin and product repository proves itself against core `main` in its own nightly; a core change that rots one is caught there, not on the core PR). Ran on AWS CodeBuild until the measured ~9-min free-runner spike retired it (Terraform/account teardown pending, deliberately last) | `.github/workflows/product-lines.yml` (free `ubuntu-latest` runner: the `core_ci` line); `promote-to-main.sh` Step 2.6 opens the PR and blocks on `gate` (req-dev-multisession-ci-gate) |
| Per-profile boot resolution | `req-dev-validation-smoke-gate` | Per-commit (`pytest`) + pre-push (`cold_boot_gate`) | CI-guarded + Gate-guarded | `tap_boot.guards.profile_resolution` (via `tap/tests/test_guards.py`) |
| Plugin compatibility floor (requires_tap) | `req-tap-plugin-extdev-compat-floor` | Pre-boot (`python -m tap.preboot`) + author-time (`validate_plugin`) + plugin CI (`tap.ci_harness`) + plugin release (`python -m tap.compat_floor`) | CI-guarded | `tap.preboot._requires_tap_gate` (reject-at-boot, refusing an absent floor or one below `COMPAT_FLOOR`) + the `requires-tap` `validate_plugin` check + `tap.ci_harness` and `plugin-release-sbom.yml` refusing a floor below `COMPAT_FLOOR`; unit-guarded by `tap/tests/test_core_version.py`, `tap/tests/test_compat_floor.py`, `tap/tests/test_ci_harness.py` and `tap/tests/test_preboot.py`, exercised end-to-end by the cold-boot gate (grid_fixtures declares a floor) |
| Plugin data health probe | `req-tap-plugin-datadir-health` | Per-commit (`pytest`) + per-spawn and per-120s in-container (the readiness set it joins) | CI-guarded units; non-critical — unhealthy when a declared directory or a configured volume is unusable, never for orphans, strays or size | `tap_plugins/datadir/health.py::probe_plugin_data`; `tap_plugins/tests/test_plugin_data_directory.py` |
| Plugin data in-use lock is flock only | `req-tap-plugin-datadir-lifecycle` | Per-commit (`pytest`) | CI-guarded | `tap_plugins.guards.plugin_data_flock_only` (via `tap/tests/test_guards.py`) |
| Plugin data root single source | `req-tap-plugin-datadir-root` | Per-commit (`pytest`) | CI-guarded | `tap_plugins.guards.plugin_data_root_resolution` (via `tap/tests/test_guards.py`) |
| Plugin dependency closure scanned for vulnerabilities (per plugin repo) | `req-tap-plugin-extdev-repo-ci-10` | Per-push/PR and nightly in each plugin repo (`plugin-ci.yml` `scan-dependencies`) | CI-guarded, fail-closed on a fixable HIGH/CRITICAL or a scan that did not complete — once a caller's pin reaches it (tap#772). Unfixed advisories are reported, not gated. New advisories are caught at the next run (the nightly: ~24h), not continuously | `tap/dependency_snapshot.py --format cyclonedx` walks the plugin's own closure (stopping at sibling plugins) from the booted venv; pinned Trivy scans it in a job with no write scope; `scripts/release_cve_gate.py --gate plugin-closure` gives the verdict and `--check-waivers` holds the plugin repo's `.trivyignore` to one reason per entry; `scripts/sbom/sarif_locate.py --plugin-subdir` locates each result on the plugin's pyproject.toml; a `security-events: write`-only job uploads it on the plugin repo's default branch. `tap/tests/test_plugin_ci_workflow.py` pins the workflow's shape, including that no job holds `contents: write` (`req-tap-plugin-extdev-repo-ci-11`) |
| Plugin nightly against core main (per plugin repository) | `req-tap-plugin-extdev-repo-ci` | Nightly, in each plugin and product repository (its own `nightly.yml` on a staggered cron, `harness_ref: main`); the shared recipe is core's reusable `plugin-nightly.yml` (req-tap-plugin-extdev-repo-ci-12) | Partially guarded — the only surface that re-runs plugin gates when CORE moves without a commit in the plugin repo (its demand signal was the 2026-08-09 pytest-9.1 incident): conformance plus the plugin's shipped suite against core `main`, red on 0 executed tests; the shared recipe files one owner issue in that repository on a red night. Coverage is per repository: tap runs no central sweep since tap's `nightly-plugins` workflow was retired with the union (tap#638), so a plugin repository without a `nightly.yml` has no coverage against core `main` at all | each plugin repository's `.github/workflows/nightly.yml`, calling core's reusable `plugin-nightly.yml` → `plugin-ci.yml`; `tap/tests/test_plugin_ci_workflow.py` pins the reusable nightly's shape |
| Plugin release SBOM (identity + conformance gates) | `req-cicd-sbom-10` | Per-plugin-release (plugin-release-sbom reusable workflow) | CI-guarded | `scripts/sbom/plugin_release.py` fail-closed gates before wheel/SBOM attestation; `tap/tests/test_sbom_plugin_release.py` |
| Plugin report contract | `req-tap-plugin-arch-install-registry-3` | Per-commit (`pytest`) + on every report build | CI-guarded | `tap_plugins/tests/test_report.py` (schema validation) |
| Plugin repository shell checked (per plugin repo, and org-wide) | `req-tap-plugin-validate-repo` | Per-push/PR and nightly in each plugin repo (`plugin-ci.yml` `repo-scope`), once a caller's pin reaches it; nightly across the org (`unified-systems-com/org-bots` `fleet-conformance.yml`) | CI-guarded, not strict (Q85b) — a failed `repo-*` check fails the job, a warning (e.g. no CODEOWNERS) is only reported. Measured 2026-09-27 against core main: 19 of 24 fleet repos fail a check (10 pin `plugin-release-sbom.yml` to `@main`; 9 carry a hand-written nightly reporter that selects its issue by title), so each caller's CI goes red on the pin bump that brings the job until its finding is repaired. Before this, no workflow ran `--repo` at all | `python -m tap_plugins.validate_plugin <repo> --repo --json`, verdict from the `repo-*` checks (`tap_plugins/validate/repo.py`); `tap/tests/test_plugin_ci_workflow.py` pins the job's shape (no `--strict`, no scope beyond `contents: read`, PyYAML in `ci-tooling`) |
| Ratchet-baseline owner issues are open | `req-dev-validation-baseline-owner` | Nightly (`baseline-owners-nightly.yml`, 09:15 UTC) + on demand | CI-guarded (nightly; not on the PR path) | `python -m tap.baseline_owners --resolve`: asks GitHub for every issue a baseline cites (job token, `issues: read`) and fails on a closed, missing or pull-request number, naming the baseline, the entry and when the issue closed. The offline half (every baseline cites a well-formed owner) is the `baseline-owners` guard; the decision logic is tested offline in `tap/tests/test_baseline_owners.py` with the lookup injected |
| Ratchet-baseline ownership (every baseline cites a well-formed owner issue; openness is the nightly row) | `req-dev-validation-baseline-owner` | Per-commit (`pytest`) | CI-guarded | `tap.guards.baseline_owners` (via `tap/tests/test_guards.py`) |
| Read-only search write detection | `req-grid-search-readonly.sec-6` | Per-commit (`pytest`) | CI-guarded | `tap_grid/tests/test_search_readonly_guard.py` |
| Recurring-task uniqueness | `req-tap-cares-task-backend-recurring-scope-4` | Per-commit (`pytest`) | CI-guarded | `tap_cares.guards.recurring` (via `tap/tests/test_guards.py`) |
| Referenced RID integrity | `req-docs-rid-integrity` | Per-commit (`pytest`) | CI-guarded | `tap.guards.rid_integrity` (via `tap/tests/test_guards.py`) |
| Release attestation gate (a version tag requires verified attestations) | `req-cicd-sbom-4` | Per-release (`publish-release-tags.yml` `retag`, before the version tag is created) | CI-guarded (fail-closed at release) | `.github/workflows/publish-release-tags.yml` verifies provenance on the index digest and both SBOM predicates on every per-arch child, refusing the promotion on MISSING or NOT OBSERVABLE; `tap/tests/test_release_gates.py` asserts the ordering and executes the gate body against stubs (release-commit workflows cannot be exercised by PR CI — tap#525). |
| Release candidate passes core_ci (a version tag requires the core_ci line, cold-boot, from-zero and upgrade lanes) | `req-dev-validation-product-line-lanes-11` | Per-release (`publish-release-tags.yml` `core-ci-line`, `core-ci-cold-boot`, `core-ci-from-zero` and `core-ci-upgrade`, before `candidate` and `retag`) | CI-guarded (fail-closed at release) — the same `core-ci.yml` definition every PR runs, on the release commit, untagged while it is gated; a tap release gates on core only, never on a product or a plugin union (tap#638) | `.github/workflows/core-ci.yml` (one definition, `lane` input; unknown lane fails in `lane-check`); `tap/tests/test_product_lines_gate.py` asserts the release calls all four lanes on the commit `release-commit` resolved, the upgrade from `previous-release`, and that `candidate`/`retag` need them (release-commit workflows cannot run on PR CI) |
| Release CVE gate (a version tag requires no fixable High/Critical) | `req-cicd-base-image-lifecycle-2` | Per-release (`publish-release-tags.yml` `release-cve-scan`, before the version tag is created) and per release-PR update (`product-lines.yml` `release-pr-cve`, through `gate`) | CI-guarded (fail-closed at release) | Pinned Trivy (`--severity HIGH,CRITICAL --ignore-unfixed`, `.trivyignore` from the release commit) in a job with no write scope; the same scan of images built from the release-please PR's tree on every update of it, required by `gate` there (`req-boot-release-tagged-last-5`); `limit-severities-for-sarif` is required for the severity scope to reach SARIF at all (tap#824), held for every severity-scoped SARIF scan by `tap/tests/test_trivy_sarif_severity.py`; `scripts/release_cve_gate.py` splits findings from a scan that never ran, both blocking; `tap/tests/test_release_cve_gate.py`. The tip scan (`publish-images` `scan`, `trivy-nightly`) stays report-only by ruling. |
| Release tagged last (a version's tag and GitHub release exist only after every release gate passed) | `req-boot-release-tagged-last-2` | Per-release (`publish-release-tags.yml` `publish-release`, after `retag`) | CI-guarded (fail-closed at release) | `.github/workflows/publish-release-tags.yml`: `release-commit` refuses anything but a release-please merge that moves the version forward and whose tag is absent or already names it (a re-run), `publish-release` needs every gate job, alone holds `contents: write`, and makes the tag at the gated commit before publishing a release on it; `release-please-config.json` `skip-github-release` keeps release-please from tagging first; `tap/tests/test_release_tag_last.py` asserts the order and runs both jobs' bodies against stubs (tap#1683). |
| Repo skill grants and shape | `req-dev-localexec-skill-grants` | Per-commit (`pytest`) | CI-guarded | `tap.guards.skills` (via `tap/tests/test_guards.py`) |
| Requirement accounting (Unaccounted ratchet) | `req-tap-traceability-accounting` | Per-commit (`pytest`) | CI-guarded | `tap.guards.unaccounted_ratchet` (via `tap/tests/test_guards.py`) |
| Requirement testability floor (zero-ACID ratchet) | `req-tap-traceability-acid-floor` | Per-commit (`pytest`) | CI-guarded | `tap.guards.acid_floor` (via `tap/tests/test_guards.py`) |
| Requirement-block metadata layout (two-line form) | `req-tap-traceability-disposition` | Per-commit (`pytest`) | CI-guarded | `tap.guards.requirement_block_layout` (via `tap/tests/test_guards.py`) |
| SBOM canary guard (TAP-specific truths) | `req-cicd-sbom-7` | Per-publish (publish-images `sbom` job, before the first-party `attest-sbom` job) | CI-guarded | `scripts/sbom/generate.py` `check_canaries` before attestation; `tap/tests/test_sbom_generate.py` |
| SBOM conformance (schema + minimum elements) | `req-cicd-sbom-11` | Per-publish (publish-images `sbom` job, before the first-party `attest-sbom` job) | CI-guarded | `scripts/sbom/generate.py` fail-closed gates before attestation; `tap/tests/test_sbom_generate.py` |
| Schema floor preflight (a pre-reset database is refused) | `req-boot-schema-floor` | Per container start (entrypoint, before the road is chosen) + pre-push (`cold_boot_gate`) | CI-guarded units; fail-closed at boot | `manage.py check_schema_floor` (`tap_boot.schema_floor`) in `docker/entrypoint.sh` and the `cold_boot_gate` step `schema:migrate`; unit-guarded by `tap_boot/tests/test_schema_floor.py` and `tap/tests/test_schema_from_models_wiring.py` |
| Scripted plugin release pre-release guard (release-plugin) | `req-dev-workspace-release` | Operator-invoked at plugin release time (`scripts/release-plugin.sh`) | Built 2026-07-09 — refuses a red release; pure pin-bump core unit-guarded | `scripts/release-plugin.sh` runs `validate_plugin --strict` + the plugin suite in-container before tagging (refuse-on-red), then bumps consuming boot profiles via `tap.plugin_release`; the bump core is unit-guarded by `tap/tests/test_plugin_release.py` |
| Secret flow | `req-tap-cares-secrets-masker-4` | Per-commit (`pytest`) | CI-guarded | `tap.guards.secret_flow` (via `tap/tests/test_guards.py`) |
| Secret leak guard | `req-tap-cares-secrets-leak-guard` | Per-commit (`pytest`) | CI-guarded | `tap.guards.secret_leak` (via `tap/tests/test_guards.py`) |
| Secrets-root resolution single source | `req-tap-cares-secrets-root-resolution` | Per-commit (`pytest`) | CI-guarded | `tap.guards.secrets_root_resolution` (via `tap/tests/test_guards.py`) |
| Service-layer boundary coverage | `req-service-boundary-guard` | Per-commit (`pytest`) | CI-guarded | `tap.guards.service_boundary` (via `tap/tests/test_guards.py`) |
| Service-layer boundary import encapsulation | `req-service-boundary-inviolability` | Per-commit (`pytest`) | CI-guarded | `tap.guards.service_boundary_imports` (via `tap/tests/test_guards.py`) |
| Spawn-env health | `req-dev-multisession-smoketest-runtime` | Per-spawn | Manual (CI-unguarded by design) | `spec-dev-multisession-smoketest.md` documented procedure |
| Spec-marker resolution | `req-tap-test-spec-linkage` | Per-commit (`pytest`) | CI-guarded | `tap.guards.spec_marker` (via `tap/tests/test_guards.py`) |
| Static typing (mypy) | `req-dev-validation-mypy-ratchet` | Per-commit (`pytest`) | CI-guarded | `tap.guards.mypy` (via `tap/tests/test_guards.py`) |
| System FIPS-provider gate (core + all plugins, global) | `req-fips-crypto-bom-system-gate` | Per-boot (`docker/entrypoint.sh`, when `TAP_FIPS_MODE=1`) | Boot-gated (fail-closed) | `python -m tap.crypto_bom --gate`: under FIPS mode, scans the assembled environment (core + every installed plugin) and TAP-ABORTs on any non-validated provider unless an OPERATOR `fips_waivers` entry (boot profile, mandatory reason) excuses it — a plugin cannot excuse itself (declare-vs-decide) |
| Teardown correctness | `req-dev-multisession-teardown-cleanup` | Per-despawn | Manual (CI-unguarded by design) | `spec-dev-multisession-teardown.md` documented procedure |
| Verified-status evidence | `req-tap-traceability-status` | Per-commit (`pytest`) | CI-guarded | `tap.guards.verified_evidence` (via `tap/tests/test_guards.py`) |
| Web render smoke (login/landing) | `req-web-nav-chrome-read-free-3` | Per-commit (`pytest -m smoke`) | CI-guarded | `tap_auth/tests/test_login_wall.py` (`@pytest.mark.smoke`) |
| Wheel-cache seed integrity (verify-before-seed) | `req-cicd-supply-chain-provenance-2` | Per-boot (entrypoint) + per-commit (`pytest`) | CI-guarded | `docker/seed_manifest.py` verify in `docker/entrypoint.sh` (fail-closed TAP-ABORT); `tap/tests/test_seed_manifest.py` |
| WOG citations | `req-wog-resolution` | Per-commit (`pytest`) | CI-guarded | `tap.guards.wog_citation_resolution` (via `tap/tests/test_guards.py`) |
| WOG entry names | `req-wog-identity` | Per-commit (`pytest`) | CI-guarded | `tap.guards.wog_name_uniqueness` (via `tap/tests/test_guards.py`) |
| WOG entry shape | `req-wog-entry-shape` | Per-commit (`pytest`) | CI-guarded | `tap.guards.wog_entry_shape` (via `tap/tests/test_guards.py`) |
| Workflow jobs run repo Python on the repo's interpreter | `req-dev-localexec-runner-interpreter` | Per-commit (`pytest`) | CI-guarded | `tap.guards.workflow_runner_python` (via `tap/tests/test_guards.py`) |
| Workflow least privilege (token boundary) | `req-cicd-runner-least-privilege` | Per-commit (`pytest`) | CI-guarded | `tap.guards.workflow_least_privilege` (via `tap/tests/test_guards.py`) |
| Write-path scenario matrix (the write matrix) | `req-grid-service-batch-matrix` | Per-commit (`pytest`; in the fast lane) | CI-guarded | `tap_grid/write_matrix/` scenarios run by `tap_grid/tests/test_write_matrix.py` through the public `write_batch` and `grift_import` surfaces, each once under `TAP_GRID_WRITE_ENGINE=per_row` and once under `auto` from the same starting grid — three things compared: what every call reported, what every hook and receiver could read, and the rows left in every table, generated ids and write-time timestamps excepted; the reference run held to a hand-authored expectation and to a reference model that must agree with it at load; two-writer schedules ordered by a row lock (`test_write_matrix_concurrency.py`); the parallel-import and cancel scenarios held as data, each an expected failure until its requirement's surface exists (`tap_cares/tests/test_write_matrix_pending.py`) |

<!-- END GENERATED MAP -->

Rows marked *(target)* describe the intended state once this spec is implemented; their guard status is honestly `Named, deferred` until then. The Map is regenerated (`manage.py guards --sync-map`) in the same change as any new or retired validation surface, and reviewed when it changes — the change to the guard/declared-surface set (and the resulting block diff) *is* the visible decision.

**Collection-scope caveat (a guard that isn't collected does not guard).** A test that the default `pytest` run does not collect is **invisible to the gate** — it passes when named explicitly and silently protects nothing otherwise. This let the 2026-07-01 login regression ship green: `tap_auth`, `tap_boot`, and `tap_cares` all sat outside the `testpaths` **allow-list**, so their tests (including `test_login_wall.py`'s render assertions) were never in the gate. The allow-list is fail-open over a scattered per-app layout — a new app is uncollected until someone remembers to list it. The fix is structural, not another list entry: `pyproject.toml` no longer sets `testpaths`, so pytest **discovers** every test file from the repo root (an ignore-list, fail-safe), and [Collection Completeness](#collection-completeness) asserts the outcome so the scope can never silently narrow again. See that requirement.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-validation-map-1 | Map is authoritative | Implemented | Every validation surface in the repository has exactly one row in the Map. A surface absent from the Map is treated as unaccounted-for. | The Map is generated from the discovered guards + `DECLARED_SURFACES`, so a guard/surface with no row cannot exist. |
| req-dev-validation-map-2 | Honest guard status | Implemented | Each row's guard status uses the defined vocabulary; manual/deferred surfaces are labeled explicitly, never implied. | Counters the false-confidence failure mode. Status is carried per-guard and per-declared-surface, rendered into the row. |
| req-dev-validation-map-3 | Co-change discipline | Implemented | Adding, moving, or retiring a validation surface anywhere REQUIRES updating its Map row in the same change. | Enforced mechanically: adding a guard/surface changes the generated block, and `test_spec_map_in_sync` fails until it is regenerated. |
| req-dev-validation-map-4 | References, not copies | Implemented | The Map points at owning specs; it does not duplicate their requirements or acceptance criteria. | Prevents cross-spec drift. Rich "why" lives in guard `description` + owning specs. |
| req-dev-validation-map-5 | Generated, not hand-maintained | Implemented | The Map inventory is generated from the discovered guards + `DECLARED_SURFACES` by `manage.py guards --sync-map`; a meta-test fails if the committed block drifts from that output. Guarded rows cannot fall out of step with the code that enforces them. | `tap/tests/test_guards.py::test_spec_map_in_sync`. Closes the stale-Map-row drift class (an "Enforced by" pointer going stale unnoticed). |
| req-dev-validation-map-6 | Every surface resolves to a requirement | Implemented | Each guard's `rid` and each declared surface's `rid` resolves to a requirement actually defined in some spec (RID heading or requirements-table cell), not merely referenced. A surface cannot point at a requirement that does not exist. | Replaces the prior "map_row ∈ prose table" check. Caught `req-dev-validation-mypy-ratchet` being referenced-but-undefined. |

### Cold-Boot Smoke Gate
----
RID: `req-dev-validation-smoke-gate`

Status: `Implemented`

The gate is an ordered, deterministic, halt-on-failure check that a freshly-built environment can boot from zero and complete one real end-to-end cycle. It adopts the established shape of [spec-dev-multisession-smoketest.md](spec-dev-multisession-smoketest.md): an ordered set of checks with expected outcomes, run top-to-bottom, where any failure halts and is reported. It runs **inside the existing compose image** — never a reimplemented environment — because the container's Python build differs from a stock host interpreter and an environment that does not reproduce the image will diverge.

The cycle, in order:

1. Fresh database (no pre-existing state).
2. `migrate` applies cleanly from zero.
3. `import_plugin_grift --all` seeds plugin data (strict; a failed bundle fails the gate).
4. One real collector runs to a terminal `CollectionJob` state through the real task backend ([Real-Backend Fidelity](#real-backend-fidelity)).
5. One scheduler fire is evaluated.
6. Resulting grid state is asserted (the collector's expected nodes/edges/batch landed).

It is explicitly **not** broad correctness coverage — that is the canary tier and the deferred per-flow suites. It is one ordered run on a fresh database with no per-test isolation; this is intentional and matches the per-session isolated-Postgres model rather than fighting transactional-rollback semantics. Wall-clock budget: **correctness and real-backend fidelity over speed**. A 10+ minute promote that the developer steps away from is explicitly acceptable (the human is offline during it by design); the gate is not optimized for latency at the cost of fidelity. The cold-boot cycle is fixed; the canary tier is the tunable lever if total time must be bounded.

**As built (Phase 1).** The gate is `manage.py cold_boot_gate` (in `tap_boot`), the single artifact local dev, `scripts/gate`, and `scripts/promote-to-main.sh` all invoke identically. `scripts/gate` provisions a **fresh scratch database** on the running stack's Postgres (a management command cannot cleanly `migrate`-from-zero its own connection), points the command's `DATABASE_URL` at it, and drops it on exit — so the cycle runs inside the existing compose image (req-...-5) without a second stack or touching the session DB. The ordered steps: `schema:migrate` (createcachetable→migrate from zero) → `schema:makemigrations` (`--check`) → `profiles:resolve` (every *installable* profile resolves; see the per-profile axis below) → `seed:boot-profile` (strict boot of the gate's profile: `--profile`, defaulting to the stack's `TAP_BOOT_PROFILE`; the CI `cold-boot` job boots `core_ci`, whose population seeds the `validation_sample` fixture's GRIFT. Named `seed:boot-base` before the 2026-07-03 baseline flip and `seed:boot-test_all` until tap#638 made the profile a parameter) → `collector:cycle` (real backend + in-process drain + PRODUCED_BATCH assertion, scheduler evaluated in the same drain) → `health`. **Measured wall-clock: ~66–107s** (green path). Because `seed:boot-profile` boots a whole profile, the gate needs that profile's plugins installed: the promote runs it with `--skip-if-not-installable`, so a stack that has not installed the named profile skips it loudly and the CI `cold-boot` job owns cold-boot truth (`req-dev-validation-smoke-gate-8`). The union still passes through the same gate in the BOM lane (`bom-boot.yml` boots `test_all` and runs `scripts/gate`) until that lane is retired (tap#638). `profiles:resolve` is install-aware through the same shared filter (`tap_boot.profile.installable_profile_ids`) that backs both the pytest profile-resolution guard and this skip predicate. The collector fired is the **deterministic offline canary** `grid_fixtures:canary` (`--collector` overrides it to drive a real domain collector): a `CollectorBase` in the neutral `grid_fixtures` fixtures plugin that emits a fixed two-node/one-edge `grid_fixtures__*` GRIFT batch from inline constants — **no network, no credentials, no filesystem read** — so the gate's real-backend cycle positively asserts grid mutation without ever flaking on an upstream being down. It is self-contained (emits its own plugin's vocabulary) and, like all of `grid_fixtures`, installs only into dev/test profiles, never a lean customer profile. Per-commit guard: `plugins/grid_fixtures/tap_plugin/grid_fixtures/tests/test_canary_collector.py`.

**Per-profile axis (agenda item 5).** The gate cold-resolves **every shipped `boot/*.boot.json` profile** against the live registries (`boot --check` → the zero-mutation pre-resolution the real boot runs), rather than making pytest discovery plugin-aware (which would fight the design and require de-hardcoding lotr from the core suites). This is the axis that catches the same bug class as the 2026-07-02 `base`-profile break — and, on the build of this gate, immediately caught a live one: `boot/samsite.boot.json`'s four fire-collector keys were still on their stale module-path scopes (`tap_plugin.aws_core.collectors.boto3_collector.collector:boto3`) after the collector-identity refactor repointed only the grift `SCHEDULED_TARGET` edges, so `boot --profile samsite` — the live-demo profile behind the active roadmap Done-Test — aborted at resolution. Fixed to `scope:key` (`aws_core:boto3`, …) and regression-locked by `tap_boot/tests/test_shipped_profiles_resolve.py`. Firing collectors that need live network/creds (aws, github) is out of the hermetic gate by design; the break lives in resolution, before any firing.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-validation-smoke-gate-1 | Cold boot from zero | Implemented | The gate starts from a fresh database; the schema is built with no pre-existing schema/data — by `migrate`, or, where the boot variable `install.schema_from_models` resolves true (its default, and what CI and dev stacks set), by `migrate_from_models` building it from the models (`req-boot-schema-from-models-2`; the real migrations from zero are core-ci's `from-zero` lane's, run on a trigger and on every release). | `scripts/gate` provisions a fresh scratch DB; step `schema:migrate`. |
| req-dev-validation-smoke-gate-2 | Seed is strict | Implemented | Strict seed; any failed bundle fails the gate. | Step `seed:boot-profile` runs the real boot of the gate's profile (`--profile`, default `TAP_BOOT_PROFILE`; CI boots `core_ci`, which seeds the `validation_sample` fixture's bundle — `tap/tests/test_core_ci_profile.py` refuses an empty population or a seeded plugin with no GRIFT, so the step cannot pass by importing nothing). After the boot the step reads the grid and fails unless every run configuration the profile's `configurations` section states is there, configuring the component named, with the settings stated (`missing_profile_configurations`; for `core_ci`, the sample action's). Population seeds through the same `seed_plugin` op `import_plugin_grift` uses; aligns with `req-dev-multisession-spawn-import-strict-1`. Named `seed:boot-base` before the 2026-07-03 baseline flip and `seed:boot-test_all` until tap#638. |
| req-dev-validation-smoke-gate-3 | One real cycle | Implemented | A collector reaches a terminal `CollectionJob` state and a scheduler fire is evaluated within one ordered run. | Step `collector:cycle`; the in-process drain dispatches the scheduler queue in the same run. |
| req-dev-validation-smoke-gate-4 | Grid state asserted | Implemented | The cycle's expected grid mutation is positively asserted, not inferred from absence of error. | Counters the false-confidence failure mode. Asserted via `PRODUCED_BATCH` edges (disposition `imported`); a documented idempotent no-op (e.g. `DIFF_EMPTY`) is a valid `complete` outcome, not a gate failure. **Drift resolved (2026-06-11):** `req-grid-edge-produced-batch` is built; the `grift_batches` field is removed. |
| req-dev-validation-smoke-gate-5 | Runs in the compose image | Implemented | The gate executes inside the existing compose stack image, not a reconstructed environment. | The container Python build is non-stock. `scripts/gate` runs the command via `dc exec web`. |
| req-dev-validation-smoke-gate-6 | Halt and report | Implemented | The first failing check halts the run and reports the failing step; the gate exits non-zero. | Verified live (a bogus `--collector` halts at step 5, skips step 6, exits 1). |
| req-dev-validation-smoke-gate-7 | Every installable profile resolves | Implemented | The gate cold-resolves every shipped boot profile whose plugins are installed in this stack against the live registries (per-profile axis); a rotted fire-collector key or missing plugin/bundle fails the gate. | Step `profiles:resolve` + per-commit `test_shipped_profiles_resolve.py`. Install-aware via the single shared filter `tap_boot.profile.installable_profile_ids` (the same one the pytest guard and the focused-skip check below use — one definition, no drift). On a full stack that is every profile. Caught + fixed the live `samsite` break on build. 2026-08-09: samsite re-homed out of `boot/` (`req-boot-bootstrap-samsite-rehome`); its resolve coverage now lives in the plugin's shipped suite — see the Map's samsite-record row. |
| req-dev-validation-smoke-gate-8 | Narrower-stack skip | Implemented | Step `seed:boot-profile` boots the gate's whole profile (`--profile`, default `TAP_BOOT_PROFILE`), so the gate needs every plugin that profile names installed, plus the plugin that registers the fired collector (the key's scope; `grid_fixtures` for the default canary). On a stack missing either the promote invokes it with `--skip-if-not-installable`; the gate emits a loud SKIP naming the profile and exits 0, delegating cold-boot truth to the CI `cold-boot` job, which boots `core_ci` on its own runner. With neither `--profile` nor `TAP_BOOT_PROFILE`, or with a profile id that names no boot record, the gate refuses to run rather than guess or skip. | The predicate is `<profile> in installable_profile_ids(...)` — the same shared filter behind the install-aware pytest lane (`req-dev-validation-collection-complete-4`) and the profile-resolution guard. A standalone `scripts/gate` (no flag) still runs fully — the skip is opt-in, so the gate stays honest for a full manual check. Until tap#638 the predicate was fixed to the `test_all` union. `tap_boot/tests/test_cold_boot_gate_manifest.py`. |

### Real-Backend Fidelity
----
RID: `req-dev-validation-real-backend`

Status: `Implemented`

This is the load-bearing requirement. The gate MUST exercise the cycle against the **real DB-backed task backend**, never the pytest `ImmediateBackend` substitute. `ImmediateBackend` runs the task inline in the enqueuing transaction, which masks exactly the bug class that motivated this spec: a row enqueued in a transaction a separate worker connection cannot yet see. A gate that runs under the substitute backend would have stayed green through the Steady-Queue incident and is therefore not a gate at all for this failure class.

This positions the gate as the real-backend, post-commit, in-process-drain tier: higher fidelity than any `ImmediateBackend` test, and complementary to — not a replacement for — the deferred out-of-process real-worker tiers owned by `spec-tap-cares-task-backend.md` `req-tap-cares-task-backend-backlog-2` (tier 2: real `SteadyQueueBackend` + worker polled for terminal state; tier 3: fork-safety CI smoke job). Those tiers remain `Named, deferred` in the Map; this requirement does not absorb them.

**Mechanism (Phase-0 proven, Phase-1 shared).** The in-process drain — extracted to `tap_cares/dev_validation.py:drain_ready_executions` and shared by the Phase-0 spike and the Phase-1 gate — is the production Steady Queue primitives without the supervisor/fork/thread-pool/polling-loop that normally *drive* them: `ScheduledExecution.dispatch_next_batch()` → `ReadyExecution.objects.claim(queues, limit, process_id)` → `ClaimedExecution.perform()`, looped to empty or a deadline. Two concrete facts established by the Phase-0 spike (`tap_cares/management/commands/dev_validation_spike.py`, run inside the compose image under real `tap.settings`): (1) `ReadyExecution.claim` short-circuits to `[]` when `process_id is None`, so the drain MUST register a synthetic `steady_queue` `Process` (no heartbeat/supervisor/fork) and pass its id, deregistering after; (2) under `manage.py` (autocommit, not pytest), `run_collection`'s `transaction.on_commit` enqueue fires immediately and the `Job`+`ReadyExecution` rows are committed before the drain claims them — the real commit boundary `ImmediateBackend` never crosses. The spike proved the linchpin end-to-end (real enqueue → commit → drain → terminal `CollectionJob`) and proved teeth (no-drain ⇒ job stays queued, `running` with `task_started_at` empty ⇒ non-zero exit; a `failed` collector ⇒ non-zero exit surfacing the readiness reason). Grid-state assertion counts `CollectionJob --PRODUCED_BATCH--> Batch` edges with `disposition="imported"` (the Phase-0 `grift_batches` drift is now closed — see the note on `req-dev-validation-smoke-gate-4`).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-validation-real-backend-1 | Not `ImmediateBackend` | Implemented | The gate configures the real DB-backed task backend; `ImmediateBackend` is never used in the gate path. | `cold_boot_gate` refuses to run under `ImmediateBackend` (`_guard_real_backend`). |
| req-dev-validation-real-backend-2 | Terminal state via real backend | Implemented | The collector reaches a terminal `CollectionJob` state through the real backend's enqueue→commit→drain path, not an inline call. | Shared `drain_ready_executions`: synthetic `Process` + `ReadyExecution.claim` + `ClaimedExecution.perform` loop; `claim` requires a non-null `process_id`. Verified live (SUCCESSFUL, 1 batch imported). |
| req-dev-validation-real-backend-3 | Defers tiers 2–3 honestly | Implemented | Out-of-process real-worker concurrency/fork/lifecycle coverage is explicitly out of scope here and tracked under `req-tap-cares-task-backend-backlog-2`. | No scope absorption; no parallel vocabulary. |

### Canary Test Tier
----
RID: `req-dev-validation-canary-tier`

Status: `Proposed`

A `@pytest.mark.smoke` marker designates the high-signal canary subset of the fast test suite: tests whose failure means "the foundation moved, dive deep," as opposed to "one feature regressed." The promotion criterion is **blast radius, not importance**: a test earns the marker only if it sits on the trunk — its failure predicts mass downstream failure (e.g. service-layer Entity creation, plugin GRIFT import landing on the grid, registry collector resolution). A narrow test of one feature's edge case is not a canary even when the feature is important. The criterion is deliberately answerable in seconds at test-authoring time, by the author — the only person who reliably knows a test's blast radius — because retrofitting canary designation later is archaeology that does not happen.

The canary tier runs under the standard fast-test environment (including `ImmediateBackend`) and therefore **does not and cannot substitute for** the [Cold-Boot Smoke Gate](#cold-boot-smoke-gate) / [Real-Backend Fidelity](#real-backend-fidelity): tagging a unit test `smoke` does not close the real-backend gap. The gate is both: the cold-boot real-backend cycle *and* `pytest -m smoke`.

Canary membership is governed as a bounded, reviewed set (see [Known-Broken Manifest](#known-broken-manifest) for the shared house pattern): the marker lives in the test, but the *set* of markers is enumerated with a one-line "what breaks downstream if this fails" per entry, and a fitness cap (runtime or count) forces eviction when a better-upstream canary supersedes one.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-validation-canary-tier-1 | Marker exists | Proposed | `@pytest.mark.smoke` is a registered marker; `pytest -m smoke` selects the canary subset. | |
| req-dev-validation-canary-tier-2 | Blast-radius criterion | Proposed | A test earns `smoke` only if its failure predicts broad downstream failure (trunk, not branch). Importance alone is explicitly insufficient. | |
| req-dev-validation-canary-tier-3 | Authored, not retrofitted | Proposed | Canary designation is applied at test-authoring time and is part of the test-writing workflow, not a later audit. | |
| req-dev-validation-canary-tier-4 | Does not substitute for the gate | Proposed | The canary tier never replaces the real-backend cold-boot gate; both run. | The substitution-backend blind spot. |
| req-dev-validation-canary-tier-5 | Bounded, justified membership | Proposed | The canary set is enumerated with a per-entry downstream-failure justification and a fitness cap that forces eviction. | Same house pattern as the known-broken manifest. |

### Known-Broken Manifest
----
RID: `req-dev-validation-known-broken`

Status: `Implemented`

Known-broken state is enumerated in a committed manifest, never held in human memory. The gate exits non-zero on any failure **not** listed, and also on any listed entry that no longer fails (stale entries are removed so the manifest ratchets toward zero). Each entry carries a one-line reason and owning context. The manifest is seeded at landing with whatever is genuinely known-broken at that moment — possibly empty.

This requirement also **names, once, the house convention** the repository has independently reached for repeatedly: a *bounded, reviewed, in-repo manifest that ratchets down* is TAP's canonical mechanism for honest coverage accounting. Its instances are the log-site-ID baseline (`spec-tap-logging.md`), the authz-coverage baseline (`spec-tap-auth-v0.md` `req-tap-auth-policy-9`), the direct-write-coverage baseline (`tap/guards/baselines/direct_write.txt`), the Gryphon executor branch-coverage floor (`tap_grid/gryphon/coverage-baseline.json`, per the Gridkin executor-branch-coverage requirement in the gryphon_playground plugin repo), this known-broken manifest, canary-set membership ([Canary Test Tier](#canary-test-tier)), and honest `CI-unguarded` spec-status labeling (`spec-tap-cares-task-backend.md`). New honesty mechanisms SHOULD follow this pattern rather than invent a parallel one — and, per [Reusable Ratchet Harness](#reusable-ratchet-harness), should increasingly share its *implementation*, not just its shape.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-validation-known-broken-1 | In-repo, not in memory | Implemented | Known-broken is a committed manifest; the gate never depends on a human remembering an exclusion. | `tap_boot/tap_boot.cold_boot_gate_known_broken.json`. |
| req-dev-validation-known-broken-2 | Ratchets down | Implemented | A failure not in the manifest fails the gate; a manifest entry that no longer fails also fails the gate until removed. | Both directions verified live (tolerate path GREEN; stale entry → RED). |
| req-dev-validation-known-broken-3 | Per-entry justification | Implemented | Each entry has a one-line reason and owning context. | Missing `step`/`reason` fails the gate. |
| req-dev-validation-known-broken-4 | Seeded at landing | Implemented | The manifest is seeded with whatever is known-broken when the gate lands; an empty manifest (effective strict mode) is the preferred state. | Seeded **empty** — the gate lands green with no known-broken. |
| req-dev-validation-known-broken-5 | Named house convention | Implemented | The bounded-reviewed-ratcheting-manifest pattern is named here as canonical; other honesty mechanisms reference it rather than reinvent. | One vocabulary across sessions. |

### Collection Completeness
----
RID: `req-dev-validation-collection-complete`

Status: `Implemented`

Every test file that exists on disk MUST be collected by the default full-repo `pytest` run, except a small, justified set of intentional exclusions. This is the guard that **validates the validator**: without it, "green" silently means "the subset pytest happened to collect passed," and the subset can drift narrower than the code with no signal.

#### Status Details

This requirement exists because of a concrete miss. The 2026-07-01 login regression shipped green while `test_login_wall.py` was red, because `pyproject.toml` `testpaths` was an **allow-list** (`["tap", "tap_grid", …]`) that omitted whole apps — `tap_auth`, `tap_boot`, `tap_cares` — so their tests were never collected by the gate. No ordinary test can catch this: the failure is in the collection scope, one layer beneath the tests.

#### Implementation

- **Discovery, not an allow-list.** `pyproject.toml` sets no `testpaths`; pytest discovers every `test_*.py`/`*_test.py` from the repo root, minus `norecursedirs` (`.venv`, `node_modules`, `build`, `dist`, dot-dirs) and the explicit `--ignore`s in `addopts`. Discovery is fail-safe (a new test dir is collected automatically); an allow-list is fail-open (a new app is uncollected until someone remembers it). The reversibility argument of `spec-security-posture.md` applies: coverage config should fail toward over-collection, never under.
- **Outcome-based guard.** `tap/tests/test_collection_completeness.py` enumerates the on-disk test files and diffs them against the set a full `pytest --collect-only .` run collects (real `addopts`, marker filter overridden to a tautology so opt-in `-m` tests are not false orphans). Any file on disk but not collected fails the guard, naming the orphan. Being outcome-based, it catches every cause — a re-introduced `testpaths`, a stray `--ignore`, an import error that drops a module — not just the original mechanism.
- **Single visible ledger of holes.** The guard's `_IGNORED_DIRS` is the one place deliberate coverage exclusions live; each entry is justified and MUST correspond to an `--ignore=` in `addopts`. A real `--ignore` not mirrored there surfaces as an orphan, forcing the exclusion to be recorded rather than hidden. The ledger currently holds one entry: `_dev-plugins`, the editable plugin-repo checkouts created by `spawn --dev-plugins` (`spec-dev-plugin-workspace.md`). Those are working copies of *other repositories* that happen to sit inside the worktree; collecting them would make this lane's result depend on which plugins a developer has checked out — the same non-determinism the ignore-list design exists to prevent — and it is the exact behaviour of a normal session, where those plugins are git-installed into the already-pruned `.venv`. Their coverage is owned by their own repo CI and by `release-plugin.sh`'s pre-release gate.

#### Development

This is the honest-coverage-accounting discipline of this spec turned on the test suite itself: the Map's `CI-guarded` rows each *assume* their test is collected, and nothing verified that assumption until now. The guard is cheap (one `--collect-only` subprocess, no test execution) and structural, so the class cannot silently recur.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-validation-collection-complete-1 | Discovery, not allow-list | Implemented | `pyproject.toml` sets no `testpaths`; test collection is repo-root discovery minus an explicit ignore-list. | Fail-safe over the scattered per-app layout. |
| req-dev-validation-collection-complete-2 | Every file collected | Implemented | A guard asserts every on-disk `test_*.py`/`*_test.py`, minus justified `_IGNORED_DIRS`, is collected by a full-repo run. | `tap/tests/test_collection_completeness.py`. |
| req-dev-validation-collection-complete-3 | Justified holes only | Implemented | Each intentional exclusion is a justified `_IGNORED_DIRS` entry mirrored by an `addopts` `--ignore`; an unmirrored ignore fails the guard. | The single visible ledger of coverage holes. |
| req-dev-validation-collection-complete-4 | Install-aware for plugins | Implemented | Plugin tests live inside the package (`tap_plugin/<slug>/tests/`). The repo-root walk NEVER collects them (site-packages is a dot-dir; editable checkouts are `--ignore`d): each lane names every installed plugin's suite through the one seam (`tap.plugin_testing` → `tap.lane_run`) and runs it as its own owner; EXPECTED membership derives from the lane's boot record and an undiscovered expected plugin is red (`tap/tests/test_lane_run.py`). Fully strict in the `core_ci` line (its record's plugins are all installed); a focused stack owns only what it booted, with the rest owned by the plugin repos' own CI (`req-tap-plugin-extdev-repo-ci`). | Not a silent narrowing: the delegation is to named, gated lanes. Distinct from `_IGNORED_DIRS` (permanent, hand-listed holes) — this hole is dynamic per stack. Before tap#369 the walk was CLAIMED to collect installed plugins' tests and did not. |

### Reusable Ratchet Harness
----
RID: `req-dev-validation-ratchet-harness`

Status: `Implemented`

> **BUILT (2026-07-02, session/validation-creation).** Extracted on demand once the
> shape had its third-plus caller (per the discipline below). `tap/ratchet.py` holds
> the Django-free compare core (`ratchet_ceiling` / `ratchet_floor` /
> `read_baseline_set`); `tap.guards` adds the `Guard` / `CeilingRatchet` base and the
> filesystem-discovered, distributed guard set. Every bespoke ratchet migrated onto it
> (authz, direct-write, log-site ×3, gryphon coverage-floor, mypy, known-broken). The
> one deferred sub-req is the provenance-carrying baseline schema (`-2`), YAGNI until a
> consumer needs it. The section below records the original demand signal + design.

#### Why now (the demand signal)

The ratcheting-baseline pattern is no longer one mechanism — it is at least four, and
two of them (the direct-write-coverage baseline and the Gryphon executor
branch-coverage floor) landed *on the same day, in independent sessions, blind to
each other*, each hand-rolling its own "measure → compare to a committed number/set →
fail on regression → tell the human to bump on improvement" loop. Independent
convergence on one shape is the signal that the shape wants a shared core. The cost
of not extracting it is N slightly-different failure messages, N slightly-different
ratchet-direction bugs, and N places the dev-validation gate must special-case when
it comes to invoke them.

#### What generalizes vs. what stays bespoke

The **measurement** is irreducibly per-surface and MUST stay bespoke — a static AST
scan (log-site, authz), a runtime `coverage.py` run (Gryphon branch, direct-write), a
full smoke cycle. Do not try to unify measurement; that way lies a framework nobody
can read.

What generalizes is everything *after* the current value is in hand:

- **Baseline artifact schema.** A common committed shape: the ratchet value
  (scalar / count / set / manifest), plus provenance (`measured_at_commit`, what was
  measured over, a human `note`). Today each invents its own file format
  (`.json`, `.txt`, inline constant).
- **Compare + ratchet-direction.** One helper each for the two directions —
  *floor* (must not decrease; coverage %) and *ceiling→zero* (must not increase;
  uncovered-count / known-broken). Both share: fail on regression with a uniform,
  actionable message; on an *un-locked improvement*, fail-or-warn telling the human to
  bump the baseline so gains are captured (the single most-repeated hand-rolled bit).
- **Honest-status reporting.** Every ratchet already owes a Validation Map row with a
  guard-status label; the harness can emit the row stub and the standard
  `Manual (CI-unguarded by design)` vs `CI-guarded` phrasing so labeling can't drift.
- **Sub-point tolerance + integer flooring** for float metrics (the Gryphon ratchet's
  `int(current) < floor` rule) so wobble is not a false regression.

Sketch: a small `tap/ratchet.py` exposing `ratchet_floor(current, baseline_path, ...)`
and `ratchet_ceiling(current, baseline_path, ...)` over a shared baseline schema, with
uniform exit codes and messages. The existing callers (Gryphon
`scripts/gryphon-coverage-ratchet`, the authz/direct-write/log-site guards) migrate to
it incrementally; none is rewritten speculatively.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-validation-ratchet-harness-1 | Shared compare core | Implemented | A single helper implements the floor and ceiling-to-zero ratchet directions, with one actionable regression message and one improvement/bump message, replacing per-caller copies. | `tap/ratchet.py` (`ratchet_ceiling` / `ratchet_floor` / `read_baseline_set`); `tap.guards.CeilingRatchet` wraps the ceiling direction. Measurement stays bespoke per surface. |
| req-dev-validation-ratchet-harness-2 | Common baseline schema | Deferred | Ratchet baselines share a committed artifact shape carrying the value plus provenance (`measured_at_commit`, scope, note). | Deferred as YAGNI: baselines remain line-per-entry text (each with a header comment); no consumer needs structured provenance yet. Revisit if a caller does. |
| req-dev-validation-ratchet-harness-3 | Emits its Map row | Implemented | The harness produces the surface's Validation Map row with standard guard-status phrasing so honest-status labeling cannot drift. | Realized more strongly than a stub: guards carry `map_row`/`rid`/`cadence`/`status`, and `render_map_markdown()` generates the row (`req-dev-validation-map-5`). |
| req-dev-validation-ratchet-harness-4 | Incremental migration, no speculative rewrite | Implemented | Existing ratchets migrate to the shared core only as they are next touched; the harness is built when it would have its second or third real caller, not before. | Migrated: authz, direct-write, log-site (×3), gryphon coverage-floor, mypy, known-broken. Guards against framework-ahead-of-demand. |
| req-dev-validation-ratchet-harness-5 | Baseline entries stay in-repo | Implemented | Reading any baseline fails outright on an entry whose path token is absolute, escapes via `..`, or falls under `DEFAULT_EXCLUDE_DIRS` (`tap_secrets` above all) — baselines are committed to a public repo, and the sync workflow is a transport from locally-observed paths into git history; this tripwire fires before the promote gate can push one. Lexical by design (no git/filesystem dependency). | `read_baseline_set` in `tap/ratchet.py`; `tap/jsonfiles.py` `_read_baseline` routes through it. Entries without a `/` path token (RIDs, counts) are not judged. |

### Baseline Ownership
----
RID: `req-dev-validation-baseline-owner`

Status: `Implemented`

A ratchet baseline freezes known violations so that its guard fails only new ones. That is honest only while someone owns the frozen set. A baseline that names no issue, or names one that has since closed, becomes permanent by default. The demand signal: a JavaScript guard in `tap_viz` froze ten plugin-route violations in a "ratchet down" baseline that cited tap#425. tap#425 closed on 2026-10-26 for an unrelated fix, and the baseline stayed for months with nobody owning it. Maintainer ruling Q126c (2026-12-19, tap#2070): *every ratchet baseline entry cites an issue, with a nightly check that fails when the issue closes.* A grandfathered violation must always be owned and visible.

**How a baseline declares its owner.** Nothing is inferred from absence:

- A **line-per-entry text baseline** carries exactly one owner line in its header, the unbroken run of `#` lines at the top of the file. `# Baseline-owner: per-entry` means each entry ends `<entry>  # owner/repo#n`. `# Baseline-owner: owner/repo#n` means one tracking issue owns the whole file. A file-wide owner fits a large, homogeneous, tracked drain (the mypy, Unaccounted and zero-ACID baselines). A small set of unrelated exceptions is per entry.
- The **cold-boot known-broken manifest** carries `"issue": "owner/repo#n"` on every entry.
- An **in-code baseline** (a frozen collection or quarantine marker in a test module) has a module-level `<NAME>_OWNER = "owner/repo#n"` string literal beside it. It is registered in `tap.baseline_owners.IN_CODE_BASELINES`.

A citation is always the full `owner/repo#n`. The `tap#n` shorthand would infer a default repository. The citation is a trailing comment: whitespace, then `#`. It is never part of the entry's key.

**Two halves.** Whether a citation is present and well formed is checked offline, on every CI run, by the `baseline-owners` guard. Whether the issue is still open changes without a commit, so it is asked every night, by `baseline-owners-nightly.yml` running `python -m tap.baseline_owners --resolve`.

**Scope.** The baselines under `tap/guards/baselines/`, at any depth, which are discovered, so a new file cannot skip the rule. Also `tap/tests/_json_file_baseline.txt`, the cold-boot known-broken manifest, and the registered in-code baselines. Plugin-owned baselines (`<plugin>/guards/baselines/`) are out of scope, because core records nothing about plugins (Q96). A plugin repository adopts the rule on its own.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-validation-baseline-owner-1 | Every baseline declares its owner | Implemented | Each registered baseline declares its owner explicitly. A text baseline has exactly one `# Baseline-owner:` line, in its header (the unbroken run of `#` lines at the top), which is `per-entry` or a full citation; an owner line anywhere else is refused. Each known-broken entry has an `issue`. Each in-code baseline has exactly one `<NAME>_OWNER` assignment. A missing declaration, a second declaration, or a per-entry entry without a citation fails the guard and names the file, the line (a known-broken entry's own line, and its `entries[i]` index) and the entry. | `tap.baseline_owners.check_offline`, run by the `baseline-owners` guard. `cold_boot_gate` refuses a known-broken entry without an `issue`. |
| req-dev-validation-baseline-owner-2 | Citations are full and well formed | Implemented | A citation is `owner/repo#n` with a positive number. A shorthand (`tap#n`), a bare number, or free text where the citation belongs fails. A per-entry comment must start with the citation, and free text may follow. | `tap.baseline_owners.parse_issue_ref`. |
| req-dev-validation-baseline-owner-3 | Citations never move the key | Implemented | Every baseline reader strips the trailing citation before comparing, so adding or changing a citation never creates a "new" or "stale" entry. A `#` inside a key (a callsite `#<disc>`) is not a citation, because a citation follows whitespace. | `tap.ratchet.split_baseline_line`, used by `read_baseline_set`. |
| req-dev-validation-baseline-owner-4 | A file-wide owner only while entries remain | Implemented | A file-wide owner on an empty baseline fails: the drain is done, the header switches to `per-entry`, and the tracking issue closes in the same change. In a file-wide baseline, an entry that carries its own comment fails, so a file has one owner. | |
| req-dev-validation-baseline-owner-5 | No baseline escapes the registry | Implemented | Every file under `tap/guards/baselines/`, at any depth, is a registered baseline, and a registered baseline that does not exist fails. A ceiling ratchet fails closed: its baseline is exempt only when it is positively a plugin's, either under an in-repo `plugins/<slug>/` that carries a `tap-plugin.toml`, or inside the installed package directory (carrying `tap-plugin.toml`) of the `tap_plugin.<slug>` module that defines the guard. Any other path outside the repository, a missing baseline file, or an in-repo file the registry does not know fails the guard. | `tap.guards.baseline_owners.ratchet_registry_problems`. Plugin baselines are the plugin's own (Q96). |
| req-dev-validation-baseline-owner-6 | Syncs keep the owner | Implemented | Regenerating a baseline keeps its owner and never invents one. Both writers, `manage.py guards --sync-mypy` and `scripts/check-rids --sync`, go through `tap.baseline_owners.render_baseline`, which shares the parser's definition of the header: every owner line the parser accepts is carried over, and each surviving entry keeps its citation. A new entry gets none, and the guard asks for one. | |
| req-dev-validation-baseline-owner-7 | Nightly: every cited issue is open | Implemented | A scheduled job resolves each distinct cited issue once. It fails when an issue is closed, does not exist, or is a pull request, and also when a lookup could not be made (a check that could not look has not passed). Each failure names the baseline, the line, the entry (or "file-wide owner of N entries"), the issue, and when it closed. The decision logic takes the GitHub lookup as an argument, so it is tested offline. | `tap.baseline_owners.resolve` / `gh_lookup`; `.github/workflows/baseline-owners-nightly.yml`. |
| req-dev-validation-baseline-owner-8 | Least privilege | Implemented | The nightly runs on the job's own `GITHUB_TOKEN` with `contents: read` and `issues: read`, and nothing else. A citation of another private repository cannot be read and reds the run. | `tap/tests/test_baseline_owners.py` pins the job's permissions; the `workflow-least-privilege` guard holds the shape. |

### Static Typing Ratchet
----
RID: `req-dev-validation-mypy-ratchet`

Status: `Implemented`

`pyproject.toml` sets mypy `strict=true`, but for a long time nothing *gated* on it, so the error set drifted to ~1200. Auditing that debt found it is overwhelmingly noise, not latent bugs — django-stubs dynamic-ORM friction (`attr-defined`, `type-arg`) plus a `no-untyped-call` cascade off untyped test fixtures — so a clean-to-zero sweep would be a ~1200-line, near-zero-value diff. The value is **forward**: freeze the audited debt and block anything *new*. `mypy .` is ratcheted through the shared [Reusable Ratchet Harness](#reusable-ratchet-harness) core (`CeilingRatchet`), keyed per `path:error-code:count` (never line numbers, so an edit that shifts lines does not churn the baseline); a new error bumps a count, which fails both teeth (new key present, and the ratchet notices the recorded key is stale). A genuinely-new `union-attr`/`None`-access on new code therefore fails at authoring time, while the baselined debt ratchets down as files are cleaned. The same change also fixed the package-mode namespace-plugin resolution (`[tool.mypy] exclude` + `py.typed` markers) that made `mypy .` double-walk and abort with "Source file found twice".

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-validation-mypy-ratchet-1 | Strict mypy is gated | Implemented | A per-commit guard runs `mypy .` and fails on any error outside the committed baseline. | `tap/guards/mypy.py::MypyRatchet` via `tap/tests/test_guards.py`. |
| req-dev-validation-mypy-ratchet-2 | Line-drift-proof key | Implemented | The baseline keys each entry by `path:error-code:count`, not line number, so unrelated edits do not churn it; a new error of the same code bumps the count and fails. | Known blind spot: fix+regress of the same code in the same file leaves the count unchanged (acceptable — the surface is noise). |
| req-dev-validation-mypy-ratchet-3 | Debt is audited and honest | Implemented | The baselined errors are recorded as audited debt (django-stubs friction + test fixture cascade), and the ratchet only moves down; a reviewed typing change re-baselines via one command. | `manage.py guards --sync-mypy`. |
| req-dev-validation-mypy-ratchet-4 | Measured from a fresh cache | Implemented | The guard runs mypy against a private temporary cache directory, never the worktree's `.mypy_cache`, so a stale or ad-hoc cache cannot change the measured error set and an unwritable worktree cannot stop the measurement. | tap#1214: on a Linux stack the container uid could not create `.mypy_cache` in the bind-mounted tree and the guard crashed rc=2. The cost is a cold run. |

### Suite Tiering & Performance
----
RID: `req-dev-validation-suite-tiers`

Status: `Proposed`

> **Forward note, not a build (jotted 2026-07-01).** Seeded for the
> validation-focused session. The corpus has grown fast (the Gryphon suites alone
> now run 7–18 minutes), and a full run has crept onto the inner loop. This is the
> tiering + acceleration strategy to pull it back off. `req-dev-validation-canary-tier`
> already owns the *membership discipline* of the fast tier; this requirement owns
> the *tiering model and the performance levers* around it.

#### The model: fast / affected / full

Three lanes, and the load-bearing insight is that the fix is usually *when each
lane runs*, not making the full run fast. A 15-minute full suite is fine if it runs
at the promote gate and not on every save.

- **Fast (smoke) — seconds, every save / pre-commit.** A curated blast-radius
  subset, governed by `-m smoke` and the membership rules in
  [Canary Test Tier](#canary-test-tier) (a test earns `smoke` only if its failure
  predicts broad downstream failure — importance alone is insufficient).
- **Affected — ~a minute, per chunk.** The tests touching what changed, selected by
  marker (`-m "not slow"`) or by test-impact analysis (below).
- **Full — the slow run, at the pre-push gate / CI only.** Everything, including the
  DB-heavy integration suites. Slow is acceptable here *by design*; this lane is the
  binary gate, not the inner loop.

#### As built — relevance-gated corpus (2026-07-08)

The first increment of the affected lane is deliberately narrow: it targets the one
surface that actually dominates the clock — the Gryphon corpus
(the `gryphon_playground` plugin's gridkin scenarios, 7–18 min). Rather than per-test impact analysis
(`testmon`, deferred), `scripts/test` makes a single coarse decision: **run the corpus
only when the diff since `origin/main` touches the executor's footprint**, otherwise
skip it with a loud, logged notice. This lets `gryphon_playground` stay in the tree
(keeping the corpus available to other sessions and as Player-3 food-for-thought)
without taxing every unrelated local edit.

- **Footprint** (conservative — errs toward *running*, because the executor compiles
  onto shared grid machinery, so a false *skip* would be a silent-wrong-result
  false-green, precisely what the corpus exists to catch): `tap_grid/` and
  `tap_api/routers/gryphon.py` (`GRYPHON_FOOTPRINT_RE` in `scripts/test`). The two
  monorepo plugin dirs the footprint named when it was built left this tree with the
  2026-07-21 eviction; the corpus is
  now collected through the installed package (`tap.plugin_testing`, tap#364/tap#370),
  and a plugin's own changes run its corpus in the plugin's own repo.
  The `tap_grid/` prefix is intentionally coarse (the whole grid read/materialization/
  edge layer, not just `tap_grid/gryphon/`); narrowing it to the executor's true
  transitive-import set — *derived*, not hand-authored, to avoid drift — is a later
  optimization. The wins land on the common cases that touch none of these: `tap_web`,
  `tap_viz`, `tap_auth`, docs/specs, and non-fixture plugin work.
- `--fast` remains the unconditional force-skip; `--gryphon` is the new unconditional
  force-run; `--fast-relevant` (2026-08-31, #254) applies the relevance gate by explicit
  request — fast lane, corpus included exactly when the footprint is touched — and is the
  promote's local lane. An undeterminable merge-base (detached/shallow clone) or a
  non-interactive invocation *with no explicit mode* defaults to **running** the corpus
  (fail toward correctness); `--fast-relevant` asked for the gate by name, so
  non-interactivity does not force-include.
- **Gate safety** (`req-dev-validation-suite-tiers-4`): a relevance-skip can never
  weaken the gate. CORRECTED 2026-08-31 (#254) — this bullet previously claimed the
  promote invokes `--gryphon` (force-full), which was true only in the cloud-inactive
  fallback; the everyday promote invoked `--fast` (unconditional local skip, corpus
  deferred entirely to the cloud gate). A stale claim reading as a guarantee is the
  presence-is-not-correctness shape. Current truth: the promote's local lane is
  `--fast-relevant` (corpus runs locally when the footprint is touched); the cloud
  `gate` runs the full corpus REGARDLESS, and remains the authority — the local run
  is earlier feedback, never the gate. The `core_ci` line runs `tap.lane_run`
  directly (never through `scripts/test`), so it cannot inherit a relevance-skip.
  The corpus stays an un-sampled gate.

#### Acceleration levers, ranked by ROI for this DB-bound suite

1. **Parallelize first — `pytest-xdist -n auto`.** The single biggest win for a
   DB-heavy Django suite, and low-effort. `TAP_TEST_JOBS` caps the worker count
   (`scripts/test` resolves it host-side, default `auto`) — the pressure valve for a
   host running several TAP stacks in one Docker VM, where `-n auto` sizes by CPU,
   ignores memory, and the OOM killer then reaps workers mid-run ("node down: Not
   properly terminated" + cross-worker collection mismatch; observed 2026-08-09,
   five stacks / 7.75 GiB VM). `pytest-django` gives each xdist worker its
   *own* test database, so it does **not** violate the standing "run overlapping
   suites as one invocation or they deadlock the test DB" rule — that rule is about
   two separate pytest *processes* sharing *one* DB; xdist is one process, N workers,
   N separate DBs. Expect roughly `cores`× on the full run.
2. **Profile before cutting — `pytest --durations=25`.** Time is rarely spread evenly;
   it concentrates in a handful of DB-seeding integration tests. Mark the offenders
   `slow` and add them to `smoke` only if they meet the blast-radius bar.
3. **Attack the per-test DB cost — the real hot spot.** `@pytest.mark.django_db(transaction=True)`
   is expensive (it truncates tables between tests rather than rolling back a
   transaction); it is genuinely required where `on_commit`/service-layer hooks fire
   (e.g. the Gridkin GRIFT seed) but should not be the default elsewhere. `--reuse-db`
   skips migrate/create-DB between local runs. A *separate* shared-seed "fast Gridkin"
   lane (seed a fixture once, run its read-only scenarios against it) would collapse
   much of the per-scenario cost — a speed lane only, since it trades away the
   per-scenario isolation the Gridkin runner contract (`spec-gridkin-v0.md`,
   gryphon_playground plugin repo) requires of the canonical suite.
4. **Test-impact analysis for the affected lane — `pytest-testmon`.** Runs only tests
   whose covered code changed (same lineage as the branch-coverage data the ratchets
   now collect). A local accelerator for deciding *what to run fast*, never a
   substitute for the full gate — its tracking DB can go stale on config/env changes.

#### Anti-patterns to avoid

- The fast tier drifting into "the important tests" instead of the blast-radius set
  (the canary-tier bar exists precisely to prevent this).
- Optimizing before `--durations` says where the time is.
- Trusting an affected/impact lane as a gate — it accelerates the inner loop; the
  full lane is what refuses the push.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-validation-suite-tiers-1 | Three named lanes | Partially Implemented | The suite exposes fast (`-m smoke`), affected (`-m "not slow"` or impact-selected), and full lanes, with a documented "which runs when". | Built: full + `--fast` lanes (`scripts/test`, documented in `docs/misc/test-parallelization-xdist-notes.md`), plus the relevance-gated Gryphon-corpus selection (`suite-tiers-5`) as the first affected-lane increment. Missing: general per-test impact selection + the `-m smoke` fast tier (membership owned by `req-dev-validation-canary-tier`). |
| req-dev-validation-suite-tiers-2 | Parallel full run | Implemented | The full lane runs under `pytest-xdist` with per-worker databases; this does not conflict with the shared-DB single-invocation rule. | `scripts/test` (`-n auto`), kept out of `addopts` on purpose. Highest-ROI lever; delivered. |
| req-dev-validation-suite-tiers-3 | Profiled, not guessed | Proposed | `slow` designations follow from `--durations` evidence, not intuition. | |
| req-dev-validation-suite-tiers-4 | Impact lane is not a gate | Implemented | Any test-impact/affected selection accelerates the inner loop only; the AUTHORITATIVE gate always runs the full lane. | Counters the substitution-backend blind spot. As corrected 2026-08-31 (#254): the authority is the server `gate` (full corpus, unconditional); the promote's LOCAL lane is `--fast-relevant` (corpus when the footprint is touched — earlier feedback, never the gate) in server-gate mode and `--gryphon` (force-full) only in the cloud-inactive fallback, where local IS the authority. The `core_ci` CI line runs `tap.lane_run` directly (never via `scripts/test`), and a non-interactive `scripts/test` with no explicit mode force-runs — so no AUTHORITATIVE path can inherit a relevance-skip. This row previously claimed the promote always calls `--gryphon`; the everyday promote called `--fast` (total local skip, corpus deferred to the cloud) — a stale guarantee, the presence-is-not-correctness shape. |
| req-dev-validation-suite-tiers-5 | Relevance-gated corpus | Implemented | The default local lane runs the Gryphon corpus only when the diff since `origin/main` (merge-base through working tree, incl. untracked) touches the executor footprint; `--fast` force-skips, `--gryphon` force-runs, `--fast-relevant` applies the gate by explicit request (the promote's local lane, #254); an undeterminable base or a non-interactive run with no explicit mode defaults to running it. | Coarse path-based first increment of the affected lane, scoped to the one dominant-cost corpus. Footprint (conservative, errs toward running): `tap_grid/`, `tap_api/routers/gryphon.py` — `GRYPHON_FOOTPRINT_RE` in `scripts/test`; the two monorepo plugin dirs it named at build time left the tree with the 2026-07-21 eviction (tap#364, tap#370), and the corpus is collected through the installed package. Local-interactive accelerator only — never weakens the gate (`suite-tiers-4`). `scripts/test`. |
| req-dev-validation-suite-tiers-6 | Promote Lane Is Scoped | Implemented | `scripts/test --fast-relevant`, the promote's local lane, runs the core walk (narrowed per `-9`), plus the `gryphon_playground` corpus exactly when the relevance gate of `-5` chooses it, and NO other installed plugin's suite (`tap.lane_run --only <slug>` / `--no-plugins`). `--fast-relevant --plugins a,b` ALSO runs the named installed suites (`--no-core` skips the core walk for just those); a slug that is not installed is refused (exit 2), never a silent green. The scope is printed, naming the suites left out. | tap#1092. A plugin's own suite belongs to its repo's CI (plugins float; `core_ci` is fixtures-only), so running every installed one on a core promote cost tens of minutes in the shadow of the server `gate`, which stays the authority (`-4`). `--plugins` exists for the core changes a plugin's own tests pin (`tap_web` / `tap_viz`) and for plugin repos with no CI. `--fast`, `--gryphon`, the bare lane and `core_ci` are unchanged. |
| req-dev-validation-suite-tiers-7 | Promote Lane Is Capped And Stoppable | Implemented | The promote runs its local lane with `TAP_TEST_JOBS` defaulting to 3 instead of `auto` (an exported value overrides it); `TAP_TEST_REUSE_DB=1` opts into `--reuse-db` for the scoped promote lane and focused runs only; the full, `--gryphon`, `--fast` and bare lanes are gates and ignore it (with a notice). At most one heavy pytest run per stack: `scripts/test`, `tap.lane_run`, `scripts/pytest-serial` and any bare `pytest` (the harness `tap.pytest_harness` takes it in `pytest_configure` on the controller, and skips collect-only, `--fixtures` and `--help` runs) take one exclusive container-local lock (`tap.pytest_lock`) and a second run waits, naming the holder. A run's pytest is its own process group; `scripts/test --stop` TERMs the lock holder, which kills the whole group (no orphaned xdist workers); the pytest child inherits the lock, so a killed holder cannot free it under a running pytest, and `--stop` kills that orphaned group from the recorded pgid. | tap#1092. `-n auto` sizes workers by CPU count and ignores that several stacks share one Docker VM; on 2026-10-21 one uncapped lane held ~6 of 8 CPUs for tens of minutes, a polling 'is pytest running?' check fired in the gap between two plugin suites and a second run overlapped it, and stopping the host-side script left the container lane running (`docker exec` forwards no signal). Tests: `tap/tests/test_pytest_lock.py`, `test_scripts_test_lane.py`, `test_lane_run.py`. |
| req-dev-validation-suite-tiers-8 | Impacted Plugin Suites Are Selectable | Implemented | `scripts/test --fast-relevant --plugins auto` adds the installed plugin suites a diff can reach: derived from each plugin's imports (source and tests) of the changed core code — by app for `tap_*`, by module for `tap` — plus the surfaces its tests declare they pin with a module-level `PINS_CORE_SURFACES = ("path/prefix", ...)` constant, read by AST. Docs, specs, tests, skills and markdown paths select nothing. The reasons print; explicit slugs are kept alongside. It is opt-in; the promote's default lane is unchanged. | tap#1092 follow-up. A conservative guess about reach, not a proof: the import graph is per app so it over-selects, and coupling that is neither imported nor declared is invisible; the server `gate` stays the authority (`-4`). A declaration is plugin-owned and needs no manifest-schema change. `tap/impacted_plugins.py`; tests `tap/tests/test_impacted_plugins.py`, `test_scripts_test_lane.py`. |
| req-dev-validation-suite-tiers-9 | Promote Lane Runs What The Diff Reaches | Implemented | In `--fast-relevant`, the core walk is narrowed by `tap.impacted_tests` to: the changed core test files; every core test file that imports a changed module, directly or through other first-party modules (a static AST scan), counting a module's parent packages as imported; every test file under a `conftest.py` that imports one, since pytest loads its fixtures without an import; all tests of an app whose non-Python files changed; the spec readers when a spec (`specs/` or an app's `specs/`) changed; and the guard suite always. Documentation alone selects only the guards. It runs the FULL walk whenever it cannot tell (a changed `conftest.py`, a change reaching the root `conftest.py` or a pytest `-p` plugin, which load for every test, a migration, a deleted or unparseable module, any path outside the apps' code and data), when there is no merge-base, and when the selection itself fails. | Advisory under `-4`: the server gate runs every core test. The full local walk took 1,148 s at load 12 on a shared host (2026-12-06) and its environmental reds disarmed auto-merge on two PRs CI passed (tap#1799, tap#1713). Coupling through the database, settings or a file read by path is invisible to the scan, which is acceptable only because the lane is advisory. |

### Lean-Boot Independence Gate
----
RID: `req-dev-validation-lean-boot`

Status: `Implemented`

Trace: `non-python` — scripts/gate-lean

The cold-boot gate ([Cold-Boot Smoke Gate](#cold-boot-smoke-gate)) runs inside the **already-running stack's venv** — a per-compose-project named volume (`venv:/app/.venv`) that holds whatever the container's boot profile installed (`core_ci` in the CI lanes). That venv-sharing is a **structural blind spot** for one failure class: a **core** (`tap_*`) module that imports a **plugin-only** dependency (e.g. `requests`, `jwt`, `boto3`). In a full venv the leaked package is already importable, so the import silently succeeds and the leak stays invisible — yet a real **lean deployment** (the `core` product baseline, a customer with a minimal plugin set, or a plugin evicted to its own repo) would fail to boot with `ModuleNotFoundError`. Booting `core` *in-process* inside the full-venv gate has **zero teeth** here; only a genuinely separate, lean-**installed** environment catches it.

**As built.** `scripts/gate-lean` stands up a **throwaway session in its own compose project** (`tap_leanboot`) — which gives it its **own `venv` named volume**, i.e. a **core-only virtualenv** — via the real spawn-off-`main` path (`scripts/spawn-session.sh --boot core`, worktree written under `WORKTREE_BASE` in system tmp, non-interactive). It boots the zero-plugin `core` profile and gates on `manage.py health --set readiness`. Because the venv is core-only, any core module that reaches for a plugin-only dependency fails at pre-boot / migrate / boot — exactly the class the in-container gate cannot see. On **any** exit the throwaway is nuked (containers, volumes, networks, worktree, branch, registry row) via `despawn-session.sh --yes` (a commitless throwaway is always CLEAN); on **failure** diagnostics (`compose ps` + web logs) are captured to a sibling `*-diag.log` **before** teardown so a red gate is debuggable — deeper post-mortem via the `/diagnose-failed-session-spawn` skill. Proven both directions on build: `core` boots healthy in isolation (GREEN, ~clean teardown, zero residue), and an injected core `import boto3` is caught RED with the `ModuleNotFoundError` captured to the diag log.

This is the second half of `req-boot-minimal-baseline` (spec-tap-boot-v0.md): the baseline flip made `core` the product baseline and the then-current plugin union a test-only tier (retired with tap#638); this gate is what keeps `core` **honestly** bootable in isolation as the code evolves.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-validation-lean-boot-1 | Isolated lean venv | Implemented | The gate boots in a separate compose project so the venv is a fresh, core-only install — not the running stack's full venv. | `scripts/gate-lean` → `tap_leanboot` project → own `venv` volume. The venv-sharing blind spot is the whole reason it exists. |
| req-dev-validation-lean-boot-2 | Real spawn standup path | Implemented | The gate exercises the actual `spawn-session.sh` standup (build → pre-boot → migrate → boot → health), not a bespoke reimplementation. | Faithful to the path a real spawn / customer standup takes; also transitively smoke-tests `spawn-session.sh`. Branches the throwaway from the invoking worktree's **HEAD** (`TAP_SPAWN_BASE_REF`), so under a promote it tests the just-merged tree — the exact tree about to become `origin/main`, which local `main` does not yet point at. |
| req-dev-validation-lean-boot-3 | Catches import leakage | Implemented | A core module importing a plugin-only dependency fails the gate. | Verified: an injected `import boto3` in a core module → RED with `ModuleNotFoundError: No module named 'boto3'` captured. |
| req-dev-validation-lean-boot-4 | Bulletproof teardown | Implemented | On any exit (success, failure, interrupt) the throwaway is fully nuked; no containers/volumes/worktree/branch/registry residue. | Trap → `despawn-session.sh --yes` with an inline `compose down -v` + `worktree remove` fallback. Throwaway lives in system tmp, never `~/tap-sessions`. |
| req-dev-validation-lean-boot-5 | Diagnose before nuke | Implemented | On failure, diagnostics are captured to a durable log before teardown so a red gate is debuggable. | Sibling `*-diag.log` (survives the worktree nuke); `/diagnose-failed-session-spawn` skill for the post-mortem. |

#### Future

- **Fast-fail on crash-loop — resolved 2026-07-03** (`req-boot-abort-signal`, spec-tap-boot-v0.md). A leak no longer waits out the 300s readiness timeout: the standup pipeline emits the `ABORT` signal (`req-tap-logging-abort-signal`) on fatal failure, and `spawn-session.sh` Step 5 tails for the rendered `TAP-ABORT:` line and checks the container-exited/restarting state — so a leak reds in seconds with its reason. `gate-lean` inherits it.
- **Profile matrix.** Today the gate boots `core` (strictest signal). A follow-on could sweep `core` + `core_dev` (and, once plugins are evicted, a representative lean customer profile) if a leak class emerges that only a non-empty lean set exposes.

### Live-API Property Fuzz

RID: `req-dev-validation-api-fuzz`

Status: `In Development`

The CI boot gates stand up a REAL, healthy, HTTP-serving instance and — before this
requirement — health-checked it and threw it away. The standup is the expensive part;
tests aimed at the live instance before teardown are nearly free (George's observation,
2026-08-10, the demand signal here). Django Ninja auto-generates the OpenAPI schema, and
schemathesis (Hypothesis-based) derives property tests FROM that schema — the same
second-engine-oracle pattern as the Gryphon differential fuzzer, pointed at the API.

**As built:** the boot + throwaway-admin + session/CSRF-mint + schemathesis two-pass logic
lives ONCE, in the reusable workflow `.github/workflows/api-fuzz.yml`
(`workflow_call`, inputs `seed` / `max_examples` / `fail_on_findings`), called in two
postures so the gate and the nightly explorer can never drift: the **required gate**
(`product-lines.yml` `api-fuzz`, pinned seed / small budget / fail-on-findings) and the
**nightly exploration lane** (`api-fuzz-nightly.yml`, random seed / deep budget /
loud but off the promote path). Both boot a dedicated
`core_dev` stack (fast, secrets-free), fetch `/api/openapi.json` with a minted session (the description is not public, `req-tap-api-route-shape-4`), and run
schemathesis (version-PINNED; bumps are deliberate diffs) in TWO passes with
the same two checks — no input may produce a 5xx, and every response must match its
declared schema. **Unauthenticated pass:** the auth wall must reject, never crash.
**Authenticated pass** (design record: `docs/misc/doc-api-fuzz-auth-design.md`): the job
runs `manage.py boot --profile core_dev` with per-run-random `DJANGO_SUPERUSER_*` env
(the same canonical auth-phase path spawn uses — no credential ever lives in a boot
profile, `req-boot-secrets`), mints a real DB session via the DEBUG-fail-closed
drive-browser `mint_session.py`, pairs it with the `csrftoken` cookie + `X-CSRFToken`
header (ninja's `django_auth` is `APIKeyCookie(csrf=True)` — without the CSRF pair every
write op collapses to 403), and fuzzes the surface BEHIND the wall as `tap_admin`
(highest-capability actor = maximal reachable surface; the service layer stays fully
engaged). A **200-canary** on `GET /api/tap_grid/entity-types/` fails the step loudly if the
minted session doesn't actually authenticate — an "authenticated" pass that silently
fuzzes 401s is the failure mode this requirement exists to forbid. **Enforcement:** the
job is in the `gate` aggregator's `needs` (tier-gated like the boot gates — runs only on
the `full` tier), findings FAIL the step (no `|| true`; bash pipefail carries
schemathesis's exit through the log `tee`), and both passes are **deterministic** — a
pinned `--seed` makes the verdict a function of the code, not the day's random draw, so a
promote is never blocked by a fresh example finding a latent bug on unrelated code. The
gate earned this: it found + forced fixes for 8 real 5xx classes (unvalidated pagination,
past-`bigint` offsets, explicit-null PATCH, escaped parse errors, NUL bytes) across its
first two runs, then ran clean. Both passes' findings still land as run artifacts.

**The exploration lane (built 2026-08-11):** `api-fuzz-nightly.yml` runs the reusable
workflow every night (cron `47 9 * * *`, `workflow_dispatch` for manual) with an EMPTY
seed (schemathesis draws a fresh random seed each run), `max_examples: 200` (~10× the
gate — it has the time), and — since 2026-09-11 — `fail_on_findings: true`. A finding
reds the run, which no gate consumes. **Where the red is read:** the double-tap landing
page renders every `github_core__github_actions_run` github_core collects org-wide
(event, conclusion, age), so a red nightly — and a nightly that never ran — is visible
where the operator already looks; nothing files an issue. The triage steps sit in the
workflow file beside the flag (download the artifact, reproduce by seed, fix, and — if
worth locking in — bump the gate's pinned seed). Before 2026-09-11 the lane was
report-only (`fail_on_findings: false`, a `::warning::` + artifact) — a discovery lane
whose discoveries reached nobody who was not already on the Actions tab, which is
presence-not-correctness in lane form. On 2026-09-11 an issue-filing reporter job was
built for this lane and, on 2026-09-14, withdrawn by operator ruling (tap#439): the
landing page is the nerve centre, not a new inbox. This is still where NEW bugs get
discovered, off the promote path, so a fresh finding never blocks a merge.

**Named open tail:** (1) ~~the nightly explorer's findings are a `::warning::` a human
must read~~ — closed 2026-09-11: a finding reds the run; surfacing that red (and a
schedule that never fires, tap#440) on the landing page is the open half; (2) a
`tap_viewer`-role DIFFERENTIAL pass — viewer writes must 403, never 500 or succeed
(authz-differential correctness is NOT covered by the admin-only pass; deliberately
deferred 2026-08-10); (3) richer surface under a plugin-carrying profile (plugin API routers) once
runtime cost is measured; (4) if the stateful phase proves non-deterministic under the
required gate (worker interleaving / server-state feedback), drop to `--workers 1` or
gate only the deterministic phases; (5) promote `mint_session.py` to a `manage.py`
command with a log line now that this is gate-load-bearing (the minted session bypasses
the login audit path — accepted on a discarded CI stack, named here).

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-validation-api-fuzz-1 | Unauthenticated fuzz runs in CI | Implemented | schemathesis over the live schema, no-5xx + schema-conformance checks, report artifact uploaded. | Now gate-blocking (see -2). |
| req-dev-validation-api-fuzz-2 | Gate flip | Implemented | In the `gate` aggregator's `needs` (2026-08-11); findings fail the step (no `\|\| true`), verdict deterministic via a pinned `--seed`. Tier-gated like the boot gates (full-tier only). | Earned it: 8 real 5xx found + fixed, then clean. |
| req-dev-validation-api-fuzz-3 | Authenticated surface | Implemented | Fuzz behind session auth with a throwaway credential: in-job boot auth phase + minted DB session + CSRF pair, 200-canary fail-closed, admin-role pass — now gate-blocking. | Viewer-role differential deferred to the open tail. |
| req-dev-validation-api-fuzz-4 | Random-seed exploration lane | Implemented | `api-fuzz-nightly.yml` runs the reusable `api-fuzz.yml` nightly with an empty (random) seed, `max_examples: 200`, `fail_on_findings: true` — discovers NEW bugs off the promote path; a finding reds the run (which no gate consumes), and the red is read on the double-tap landing page from the collected `github_actions_run`s. | One reusable workflow; the gate and this lane are two callers, cannot drift. `fail_on_findings: false` and the `::warning::` posture were the state from 2026-08-11 to 2026-09-11; an issue-filing reporter was built that day and withdrawn 2026-09-14 by operator ruling (tap#439) in favour of the landing page. |

#### Known-flake ledger (cross-session)

Now that this job is gate-blocking, a failure in its **harness standup** (stack boot, admin
mint, session mint — everything before the first fuzz request) is a **false red on the
promote path**, not a fuzz finding. Sessions MUST append recurrences here rather than
re-running past them silently — this ledger is the cross-worktree memory that
distinguishes "one-off infra flake" from "recurring boot-path concurrency defect".
Disposition rule: a setup-phase failure is re-run once and logged; **on recurrence**, it
graduates to a real investigation (boot-path concurrency under CI's cold Postgres) and
the job's retry/demotion posture gets a deliberate decision — a required gate that reds
on its own scaffolding erodes trust in every red. Feeds the flaky-test-tracking half of
`req-cicd-pipeline-observability` (spec-cicd-hardening.md).

| Date | Where | Symptom | Disposition |
| --- | --- | --- | --- |
| 2026-08-11 | PR #22 run (typing-only deps diff) | `psycopg.errors.DeadlockDetected` in the job's boot auth phase ("Run boot with a throwaway admin"), before any fuzz request | Initially judged harness flake (system under test byte-identical to main at runtime). Gate was green only because that PR's workflow snapshot predated the gate flip. **RECURRED same day — superseded by the next row.** |
| 2026-08-11 | Multiple additional api-fuzz failures on other runs, same day | `psycopg.errors.UndefinedTable` in the boot `grid_infra` phase before any fuzz request — flaky, a DIFFERENT table each run (`grid_fixtures__constrained_source`, then the CORE table `tap_arrangement`) | **ROOT-CAUSED + FIXED (session/unified); api-fuzz green after b70d7f93.** The victim being a *core* table (tap_viz `tap_arrangement`, not a plugin) proved the real root is a **migrate-vs-boot RACE**, not the plugin divergence: the readiness gate polled `manage.py health`, which checks DB reachability + the cache table — both true once the entrypoint's `createcachetable` runs, which PRECEDES `migrate` — so health went green while `migrate` was still applying migrations, and boot's `grid_infra` granted `SELECT` on a not-yet-migrated table (whichever migration hadn't been reached). Fix in the right layer: a **critical `migrations` readiness probe** in tap_health (`MigrationExecutor` plan empty == current), so `manage.py health` — and every readiness consumer polling it — waits for migrations by construction; the per-workflow `migrate --check` band-aid was reverted. A SEPARATE latent bug surfaced alongside and was also fixed: the two-source `INSTALLED_APPS` divergence (`TAP_PLUGINS` authoritative via `preboot.resolved_plugin_app_configs()`, collapsing the settings.py/plugin_testing.py copies) — real, but not this flake's cause. Full probe-set follow-ups are recorded in `spec-tap-health-v0.md` (`req-tap-health-selection` + the deferred probe list). |

### Baseline Fixture Vocabulary
----
RID: `req-dev-validation-baseline-vocabulary`

Status: `Implemented`

A small set of plugin-supplied node/edge vocabularies is **not optional** to the core suite: core-located tests in `tap_grid/`, `tap_api/`, `tap_web/` … import `tap_plugin.<slug>` models and assert on `<slug>__*` entity types directly. A stack whose boot profile omits them cannot exercise the grid spine — service layer, FLIP, OCC, history, GRIFT, purge — at all. That requirement MUST be derived from the installed set and stated once, loudly, rather than left to prose.

#### Status Details

This requirement exists because of a concrete miss. `boot/core.boot.json` is `"plugins": []` by design (the product baseline installs nothing), while ~30 core test files import `tap_plugin.grid_fixtures` with no guard — because the invariant lived only as prose, in `tap.plugin_testing`'s docstring (*"the always-installed `core_dev` baseline … never needs guarding"*) and in `core.boot.json`'s own description. Nothing derived it. On any profile without the vocabulary the suite produced ~30 unexplained `ImportError`s, none naming the cause or the fix. Focused product-line sessions hit this on every promote.

#### Implementation

- **One declaration.** `tap.plugin_testing.BASELINE_PLUGIN_SLUGS` is the executable statement of which vocabularies the core suite is written against.
- **Derived, not proxied.** `missing_baseline_plugins()` reads `installed_plugin_slugs()` — the same `TAP_PLUGINS` resolution `tap.settings` uses for `INSTALLED_APPS`, so the harness and settings cannot disagree. Neither `profile_kind` nor `TAP_TEST_MODE` is consulted: both can be true while the vocabulary is absent (`git_serious` is `dev_local` and carries none), and `TAP_TEST_MODE` is true in *every* pytest run by construction, including the failing ones. A classification is not the fact.
- **Fails, does not skip.** The gate is `pytest_collection_modifyitems` in `tap.pytest_harness` (the harness rides `addopts`, so it arrives in every invocation mode — a conftest does not, `req-tap-test-fixtures-4`). It raises `pytest.UsageError` once, naming the missing slugs, what is installed, and the profile to boot. `requires_plugins`' skip disposition is correct for an *optional* plugin and wrong here: skipping would report green having exercised none of the spine, and that green feeds the promote gate.
- **Scoped to core runs.** Only fires when core-located items are collected, so `pytest --pyargs tap_plugin.<slug>` (plugin-CI lane 2) is unaffected — a plugin's own profile has no reason to carry core's fixture vocabulary.

#### Development

The profile convention this enforces is the `core` / `core_dev` split: the product baseline installs nothing, and its `_dev` counterpart adds the fixture vocabulary so the suite can run. Every product line inherits that split — a line whose `_dev` profile omits the baseline cannot run the core suite, and this gate is what says so out loud instead of leaving it to be rediscovered.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-validation-baseline-vocabulary-1 | Declared once | Implemented | The baseline set is a single value (`tap.plugin_testing.BASELINE_PLUGIN_SLUGS`), not prose repeated across modules and boot profiles. | Replaced two prose assertions that no code read. |
| req-dev-validation-baseline-vocabulary-2 | Derived from the installed set | Implemented | Missingness is computed as baseline-minus-`installed_plugin_slugs()`, the same resolution `INSTALLED_APPS` uses. | Presence-is-not-correctness: a profile classification that *exists* is not the fact being asserted. |
| req-dev-validation-baseline-vocabulary-3 | Fails loudly, once | Implemented | A core run without the vocabulary raises a single `pytest.UsageError` naming the missing slugs, the installed set, and the profile to boot. | Replaces ~30 unexplained collection errors. Deliberately not a skip. |
| req-dev-validation-baseline-vocabulary-4 | Scoped to core runs | Implemented | The gate fires only when core-located items are collected; plugin-only invocations (`--pyargs`) are unaffected. | Path-based scoping; in-worktree plugin checkouts (`plugins/`, `_dev-plugins/`) are other repositories, not core. |

### Promote-Path Enforcement
----
RID: `req-dev-validation-promote-hook`

Status: `Implemented`

Trace: `non-python` — scripts/promote-to-main.sh

The promote path MUST run the gate before advancing `origin/main` and refuse to push on red. This covers `scripts/promote-to-main.sh` and the documented manual fallback sequence (the all-sessions orchestrator, `scripts/promote-all-sessions.sh`, is retired: owner ruling 2026-12-04, Q55b). **As built the promote path composes three validation surfaces**, with the pytest lane's local depth mode-dependent since the server gate went live (corrected 2026-08-31, #254 — this paragraph previously described only the cloud-inactive composition as if it were the everyday one): in **cloud-inactive fallback** mode the **full pytest lane** (`scripts/test --gryphon` — force-full, local is the sole authority); in everyday **server-gate** mode the local lane is `scripts/test --fast-relevant` (Gryphon corpus included exactly when the diff touches the executor footprint — earlier feedback for executor surgery, per #254) while the required server `gate` runs the full corpus unconditionally and remains the authority — which catches unit/functional regressions the cold-boot cycle structurally cannot (e.g. a stale collector key red'ing a unit test — the exact class that shipped to `main` red *because no promote gate existed yet*: the 2026-07-02 collector-identity refactor left the module-path key in `test_orchestrator.py`'s `_KSI_COLLECTOR` fixture, and the ungated promote published it) — then the **cold-boot gate** (`scripts/gate`), then the **lean-boot independence gate** (`scripts/gate-lean`, [above](#lean-boot-independence-gate)) which catches the core→plugin-dep import-leakage class the full-venv cold-boot gate structurally cannot. All three must be green; any red aborts before the atomic push. This is the reciprocal of `req-dev-multisession-promote-gate` in [spec-dev-multisession.md](spec-dev-multisession.md): that spec owns the requirement *on the promote workflow*; this requirement owns the gate *contract it invokes*. The two cross-reference and MUST stay consistent.

The gate runs after the pre-push merge (so it validates the exact tree that will become `origin/main`) and before the atomic dual-refspec push. On red, the push does not happen and the failure is reported; `origin/main` is never advanced past a tree that failed the gate. This is the mechanical enforcement of the otherwise prose-only "no messy/broken state to main" discipline that protects every spawned session.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-validation-promote-hook-1 | Gate before push | Implemented | The promote path runs the gate after the pre-push merge and before the atomic push. | `scripts/promote-to-main.sh` Step 2.5 (after merge, before atomic push). Cloud-inactive: full lane (`scripts/test --gryphon`) → cold-boot → lean-boot, local as sole authority. Server-gate mode: local `--fast-relevant` lane (#254) as fast feedback, with the required server `gate` (full corpus + boot gates) the blocking authority. Either way the tree that becomes `origin/main` is validated by a full lane before merge. |
| req-dev-validation-promote-hook-2 | Red blocks the push | Implemented | A failing gate aborts the promote; `origin/main` is not advanced. | `scripts/gate` non-zero → `fail` before Step 3. |
| req-dev-validation-promote-hook-3 | Covers script and fallback | Implemented | Enforcement applies to `promote-to-main.sh` and the documented manual sequence. | The all-sessions orchestrator that once called `promote-to-main.sh` per session is retired (owner ruling 2026-12-04, Q55b). |
| req-dev-validation-promote-hook-4 | Reciprocal consistency | Implemented | This requirement and `req-dev-multisession-promote-gate` cross-reference and stay consistent; neither restates the other's substance. | |

### Per-Product-Line CI Lanes
----
RID: `req-dev-validation-product-line-lanes`

Status: `Proposed`

**The parallelization axis is the product, not the test suite.** TAP's products *are*
boot profiles: a product line = a plugin-pack + boot profile (`samsite`; a FedRAMP line
— now the evicted `fedramp_20x_ksi` repo; customer-specific lines). Rather than shard one
monolithic all-plugins run for speed (the parked free-runner sharding, retired with the union),
validate **each product line on its own lane** — booting *that line's profile*, running
*that line's tests* (install-aware collection, `req-dev-validation-collection-complete`,
scopes to core + the booted profile's plugins), in parallel across lines. This
parallelizes along a *meaningful* boundary (each lane validates a real deliverable),
scales with the business (new line = new lane), and sidesteps the monolithic-union
sharding flakiness because each lane is a deterministic, smaller profile.

**Within one line, shards of that line are allowed (2026-12-06).** The product axis still decides
*which* lanes exist. But the `core_ci` line alone grew to a 12–22 minute test step, the critical
path of every PR round, so it may be split into duration-balanced shards of the same lane
(`req-dev-validation-product-line-lanes-15`). That is the maintainer's ruling (ci-speed Q1),
measured against the parked 2026-07 attempt: its blocker, the per-worker migration race, has
since been fixed by the template database, and its balance problem by recorded per-test
durations (`-14`). Each shard boots the same profile and runs a disjoint share of the same
tests, so the lane still validates one deliverable. Since tap#366
the everyday PR lane is `core_ci` (core + the fixture plugins; the github_core canary left it with tap#638); the union **PR line was
eliminated 2026-09-10** (tap#369, George's ruling: do what it says on the tin or go — it walked the
core tree and never the installed plugin suites, so its green claimed a full set it did not run).
**The union itself was retired with tap#638** (ruling George 2026-09-25): tap does not know its
consumers, so no lane here boots a set of plugins beyond the fixtures. Each plugin and product
repository proves itself against core `main` in its own nightly
(`req-tap-plugin-extdev-repo-ci-12`); a product that pins a set of plugins owns the full check of
that set. The coverage consequence is stated, not hidden: a plugin repository without a nightly has
no coverage against core `main` at all, rather than the partial coverage the union once gave it.

#### Suite ownership

Every lane's collection derives from ONE seam — `tap.plugin_testing` consumed by `tap.lane_run` —
never from a repo-root walk that happens to find things: pytest's directory collectors prune a
named path under an ignored or dot directory once the root is also an argument, so the
single-invocation shape `pytest <plugin dirs> /app` collects the core walk alone (measured
2026-09-10: 4066 items with or without six seam dirs; the dirs alone, 597). The runner runs the
core walk (minus every plugin dir under the root) and each installed plugin's shipped suite as
separate invocations, derives EXPECTED membership from the lane's boot record, and reports
collected / passed / failed / skipped / deselected / executed per owner in the job summary.

| Lane | Boots | Owns (suites it must execute) | Red when |
| --- | --- | --- | --- |
| `core_ci` (PR gate via `product-lines.yml`; release gate via `publish-release-tags.yml`; one definition, `core-ci.yml`) | `boot/core_ci.boot.json` | core + the three fixture plugins, each by owner; the Gryphon corpus (`gryphon_playground`) is `--require`d to execute | an expected plugin is not discovered; a suite with test files collects 0; a suite collects but executes 0; the corpus not executing; pytest fails |
| plugin repo CI (`plugin-ci.yml`) | the plugin's in-package `ci` record at its `requires_tap` floor (per PR/push); core `main` nightly (`plugin-nightly.yml`, `harness_ref: main`) | that plugin's own suite (`pytest --pyargs tap_plugin.<slug>`) | 0 executed tests (tap#365) |
| `scripts/test` (local) | whatever this stack booted | core + the booted profile's installed suites; `--gryphon` requires the corpus, `--fast` excludes it; a focused invocation (a path, a node id, `-k`) goes straight to pytest | the runner's rules |


**The `samsite` line left tap's PR checks on 2026-09-25 (tap#638; George's approval of the
removal that day).** tap-plugin-samsite owns its record (`req-boot-bootstrap-samsite-rehome`), and
its own CI boots its in-package `ci` record and runs its shipped suite — including the record
cold-resolve, `tap_plugin/samsite/tests/test_boot_record_resolves.py` (`-rehome-4`) — green on its
`main` at `56c1e29b`. The earlier precondition (tap#364's review amendment: delete the line only after
the product-journey successor, tap-plugin-samsite#4, is observed green) was **not** met: that
journey workflow does not exist yet, and #4 stays open as its own work. What tap gives up is named,
not hidden: a core change that rots the samsite record is no longer caught on the core PR that
causes it — it is caught by tap-plugin-samsite's own nightly, which runs its plugin CI against core
`main` every night, and by samsite's own CI on its next change. (Until tap#638 retired it, tap's
central `nightly-plugins` sweep also ran it; samsite's legs there were green on run 36148706436.)

**Vehicle: free GitHub-hosted runners (`ubuntu-latest`).** Each lane is an ordinary
matrix job on a free 4-vCPU runner; the CI compose overlay (tmpfs + fsync-off
Postgres) and the per-profile template DB, built from the models
(`scripts/build-test-template` + `TAP_TEST_DB_TEMPLATE`), make setup fast and
race-free anywhere. **Runner history:** the lanes ran on per-line AWS CodeBuild
runners (8 vCPU, in-account IAM — decision 2026-07-08) until the CodeBuild-cancel
spike (2026-08-10) measured the identical then-current union job at ~9 min on a free runner
vs ~7 min on CodeBuild — under the consolidation threshold, and the in-account-IAM
rationale had lapsed (all plugin repos public since 2026-08-08; no Secrets Manager
round-trip; no Bedrock lane exists yet). CodeBuild retired; the Terraform under
`ci/terraform/codebuild-runners/` remains in-repo as the worked example until the
account-180731181784 teardown (deliberately last in the migration plan). If an
in-account lane returns (e.g. live Bedrock), that Terraform is the restore point.
Full evaluation + measurements:
[doc-dev-validation-ci-runner-strategy.md](../docs/misc/doc-dev-validation-ci-runner-strategy.md).

| Sub-RID | Name | Status | Acceptance | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-validation-product-line-lanes-1 | One lane per product line | Implemented | Each product line (profile) validated in tap's checks has a lane that boots *that* profile and runs *that* line's tests; lines run in parallel. Since tap#638 the only line here is `core_ci`, called from `product-lines.yml` as the reusable `core-ci.yml` (a new line would be a new caller job); product lines (`samsite`) are proven in their own repositories' CI. | Meaningful (product) axis. The union superset lane that stood beside it was retired with tap#638. Both lanes proven green on CodeBuild (2026-07-08) and on free runners (2026-08-10 spike + first flipped gate run). |
| req-dev-validation-product-line-lanes-2 | ~~CodeBuild GHA runner~~ Free GHA runner | Superseded | Was: each lane on an AWS CodeBuild project registered as a GHA runner. Superseded 2026-08-10 by the measured free-runner consolidation (identical job ~9 min vs ~7; `-n auto` tuned: 233s@4 workers vs 256s@8 on 4 vCPU). | Terraform retained in-repo as the restore point until the account teardown; see the Vehicle prose above. |
| req-dev-validation-product-line-lanes-3 | Per-profile template clone | Implemented | Each lane builds a per-profile template DB and workers clone it (`TAP_TEST_DB_TEMPLATE`), eliminating the per-worker test-DB build race + speeding setup. Since tap#1258 the template is built from the models with every migration recorded as applied (`manage.py migrate_from_models`, `req-boot-schema-from-models-4`), not migrated from zero; the real migrations are replayed by the from-zero parity lane (`req-boot-schema-from-models-5`). | `scripts/build-test-template`; `tap/test_settings.py`. Tier-0 RAM-backed Postgres (`docker-compose.ci.yml`) gave a further ~3.9× on the test lane. |
| req-dev-validation-product-line-lanes-4 | In-account capability, least-privilege per line | Implemented | Each lane's IAM role is per-line (grants can diverge) and grants only what that line tests need — native Bedrock and/or scoped `aws_core` STS, plus a per-line `GetSecretValue` grant on the plugin-pull secret for lines that git-install private plugins (`needs_plugin_pull`). The AWS-native reason to run CI here. | `ci/terraform/codebuild-runners/iam.tf`, `secrets.tf`; reuse the External-ID discipline from `plugins/aws_core/.../handoff/cross-account-role.yaml`. |
| req-dev-validation-product-line-lanes-5 | IaC in-repo, state out | Implemented | The provisioning is Terraform tracked in-repo; state + real tfvars (ARNs/account ids) are gitignored, never committed. The plugin-pull secret is a shell only (no `secret_version`) so no secret material lands in tfstate. | `ci/terraform/codebuild-runners/.gitignore`, `terraform.tfvars.example`, `secrets.tf`. |
| req-dev-validation-product-line-lanes-6 | Promote-gate + Map row when live | Implemented | The `core_ci` lane is the promote gate (`promote-to-main.sh` Step 2.6 opens the PR and blocks on `gate`, option B, reciprocal of `req-dev-multisession-ci-gate`). History: the `test_all` union lane held this role from 2026-08-10 (superseding the free-runner `all-plugins.yml`, retired tap#364) until 2026-09-10, when tap#369 eliminated it. Map row via `DECLARED_SURFACES` ("Per-product-line CI lanes (free GitHub runners)"). | The gate bootstrap-skips the one promote that first lands `product-lines.yml` on `origin/main`, by construction (same detection as the original all-plugins gate). |
| req-dev-validation-product-line-lanes-7 | Change-tier gating (docs/specs shortcut) | Implemented | The `setup` job classifies the diff vs `origin/main` with `scripts/change-tier` (fail-closed: empty/missing-base/unknown paths → `full`): **docs** (inert documentation only — `docs/`, `plan/`, root `*.md`, LICENSE/NOTICE, and skill PROSE `*/skills/*.md`) skips the product lanes, boot gates, and api-fuzz; skill markdown joined the docs tier 2026-09-10 (tap#410) because no lane opens a `SKILL.md` — the full battery cost ten minutes and asserted nothing about it. The `.md` is load-bearing: a skill directory is not prose-only (`tap_web/skills/drive-browser/` ships `drive.py` and `mint_session.py`), and a blanket `*/skills/*` would give executable code a prose-speed gate. What the docs lane SHOULD assert about a skill — that the paths, scripts and RIDs it cites resolve — is proposed in tap#409, and matters more now that this is the only gate a skill gets; **specs** (any `specs/` markdown — parsed by tests: the Map-sync meta-test, RID resolution) runs the `core_ci` lane narrowed to the core test files that read the specs, `tap/spec_reader_tests.txt` (`tap.lane_run --no-plugins --core-files`), and skips the boot gates + non-core lanes. A spec-text diff cannot red a test that never reads a spec. The promote mirrors it locally (tap#1373): in `fast` mode a specs-tier diff runs `scripts/test --spec-readers` — the same `--no-plugins --core-files tap/spec_reader_tests.txt` set — instead of the full `--fast-relevant` core walk, so what would red the server's specs-tier lane reds locally first. The list is MEASURED, not curated: every other `core_ci` line loads `tap.spec_read_audit`, which records each `open`/`listdir`/`scandir` under a repository `specs/` directory and charges it to the test file, the module being collected, or every requester of the fixture that made it. The lane then fails if a recorded reader is missing from the list, so a new spec reader fails the PR that adds it. The hook is installed when the plugin is imported, before any `conftest.py`. A spec read that no test can be charged with (a conftest, a plugin or a session hook) fails the check outright, because the tests it feeds cannot be named; pytest listing a directory is not counted. Reads made by a subprocess are invisible to the recorder, and none of the core suite's subprocesses read the specs (measured 2026-11-21). Until tap#1301 the specs tier ran the whole lane, on the reasoning that a curated subset would go stale; measuring it on every other lane is what removes that objection; **full** runs the whole battery. The `gate` aggregator accepts a skip ONLY where the tier justifies it; any other skip, a cancelled job, or a failed `setup` remains a failure. `secret-scan` and `dco` are always-on: docs leak credentials too, and docs commits still need sign-offs. The promote's local fast lane applies the same tier (docs → skip local pytest/boot; never in sole-authority mode). | Same PR flow, same single required check — retires the loud admin direct-push as the everyday docs shortcut. Trust note: the classifier runs from the PR's tree, the same trust model as every check on `pull_request`; the merge-queue endgame (`merge_group` runs the base branch's workflow) is the enforcement backstop for untrusted PRs. |
| req-dev-validation-product-line-lanes-8 | The `core_ci` line IS the PR gate | Implemented | The PR gate runs the `core_ci` line — `boot/core_ci.boot.json`: core + the three fixture plugins the core suite is built on (grid_fixtures, gryphon_playground, validation_sample), and no product component — through `tap.lane_run` (core walk + each plugin suite by owner, membership from the record, execution in the summary), with the Gryphon corpus `--require`d to execute on every PR. The `cold-boot` job boots the same `core_ci` profile on the `full` and `boot` tiers and runs `scripts/gate` over it (`seed:boot-profile`); `gate` accepts its skip only on the docs/specs tiers. On those two tiers the fixture plugins' suites, and the corpus `--require` with them, run in the `cold-boot` job after `scripts/gate`, and `line` runs the core walk alone (`--no-plugins`, membership still checked against the record). On the specs tier, where `cold-boot` skips, `line` runs them all. The flag that moves them is `cold-boot`'s own `if`, so no tier runs the suites nowhere. A release runs them all in `line`. The `test_all` PR line was eliminated 2026-09-10 (tap#369/#374) once every displaced plugin suite had been observed green in its own repo (tap#365). github_core and its dependency closure left `core_ci` with tap#638: product components are proven in their products' lanes. | tap#366, tap#369, tap#638. Bounded by `tap/tests/test_core_ci_profile.py` (exactly the fixture plugins; the fixtures' closures stay inside the set; population seeds a fixture that declares GRIFT). The profile owns its pins. Workflow shape: `tap/tests/test_product_lines_gate.py`. The suites moved to `cold-boot` because `line` is the PR's critical path and `cold-boot` finishes about 7 minutes earlier (product-lines run 44946128793 on tap#1296, 2026-11-21: `line` 573 s, of which about 115 s are plugin suites; `cold-boot` 115 s). |
| req-dev-validation-product-line-lanes-10 | The battery is base-independent | Implemented | `product-lines.yml`'s `pull_request` trigger carries **no `branches:` filter**, so every PR runs the battery whatever its base. A `branches: [main]` filter matches the PR's BASE, and with it a stacked PR — which the multi-session workflow recommends for dependent work — fired no workflow at all: no `setup`, no lanes, no `gate`. Observed 2026-09-16 on two PRs with **zero** product-lines runs each, one sitting `BLOCKED` on a `gate` that could never arrive and the other reading **`CLEAN`** while never having been tested. Retargeting to `main` does not recover it: a base change emits `pull_request` `edited`, which is not in the default type set. Safe because tiering does not key off the PR base — `setup` runs `scripts/change-tier origin/main`, always against main, so a stacked PR is measured against main and gets a tier at least as high as it would have, never lower. | tap#484. **Do not add `edited` to recover a retarget**: `on:` cannot narrow it to base-changes-only, and `gate` asserts `setup` succeeded, so a title-only edit would skip every job and turn a healthy PR permanently red. Nor make `gate` tolerate absent lane results — a workflow that never ran has no `gate` job to be tolerant with. The cost is CI on non-main-base PRs, bounded by `concurrency: cancel-in-progress` and the change tiers. |
| req-dev-validation-product-line-lanes-9 | The `boot` tier | Implemented | `scripts/change-tier` prints `boot` when any input of the bill of materials is in the diff — derived from the ONE declaration `tap/bom_inputs.py` (`BOM_INPUTS`: the boot records, `uv.lock`, `pyproject.toml`, `docker/Dockerfile*`, the entrypoint, the OpenSSL FIPS provider pin + key file, `docker-compose*.yml`, `.env`, `tap/preboot.py`, `tap_boot/`, and anything under a record's editable/path source), never from globs restated in the script; every consumer treats `boot` as at least `full` — every lane, boot gate and api-fuzz runs and `gate` accepts no skip; `promote-to-main.sh` reads the same tier and runs the local boot gates on it. Until tap#638 the tier also required the union's BOM lane through `gate`; that lane is retired, and the declaration stays because the promote's local boot gates derive from it. Fail-closed like the other tiers. | tap#366, tap#379 (a lockfile-only PR, PR# 373, was `full` under the two-glob proxy). `tap/tests/test_change_tier.py` (every declared input + an editable path), `tap/tests/test_bom_inputs.py` (drop-one, the boot's read set is declared, the workflows' uv-cache `hashFiles` equal the declared `RESOLUTION_INPUTS`). |
| req-dev-validation-product-line-lanes-11 | A release gates on core_ci, defined once | Implemented | `publish-release-tags.yml` runs the `core_ci` line, the cold-boot gate, the from-zero replay (`req-boot-schema-from-models-5`) and the upgrade from the previous release (`req-boot-upgrade-parity-7`) on the exact release commit (`ref`: the commit `release-commit` resolved, untagged while it is gated, `req-boot-release-tagged-last`) before `candidate` and `retag`; a red leaves the version untagged and unreleased. All four run from ONE definition, `.github/workflows/core-ci.yml` (`workflow_call`, inputs `ref`, `lane` and, for `upgrade` only, `upgrade_from`), which `product-lines.yml` also calls for its `line`, `cold-boot`, `from-zero` and `upgrade` jobs — so a release is gated on exactly what every PR is gated on, and no copy of the job bodies exists to drift. One lane per call keeps a separate result per lane for `gate`; an unknown `lane`, an `upgrade` call without `upgrade_from` `latest-release` or `previous-release`, or an `upgrade_from` on another lane fails in `lane-check` rather than skipping every job into a green call. A tap release gates on core only, never on a product or a plugin union. | Ruling George 2026-09-19, restated 2026-09-25; tap#638. Superseded the retired BOM lane's release-candidate criterion. The from-zero and upgrade lanes since tap#1420: until then a release ran only the two model-built lanes, so it never migrated. `tap/tests/test_product_lines_gate.py` (`test_a_release_gates_on_core_ci_not_on_the_union`, `test_core_ci_is_defined_once_and_fails_closed_on_an_unknown_lane`). Release-only workflows cannot run on PR CI; the first real exercise is the next release-please merge. |
| req-dev-validation-product-line-lanes-12 | Main is proven nightly | Implemented | `product-lines.yml` carries a `schedule` trigger (cron `23 8 * * *`, clear of every other cron in the repo), so the whole battery runs against `main`'s own content once a day. On `schedule` the ref is `main`, so `setup`'s `scripts/change-tier origin/main` sees an empty diff and fails closed to `full` (every lane, boot gate and api-fuzz runs). A job AFTER `gate`, `owner-issue`, runs only on `schedule`: a `failure` files ONE open issue ("Nightly red: tap main") or comments on the existing one, a `success` closes it, and a cancelled or skipped `gate` changes neither. The existing issue is matched by author (the Actions bot) AND a hidden body marker, never by title; the listing passes `--limit` and fails if it reaches it; a `concurrency` group serialises the job. It holds `issues: write` only and checks out no repository code. There is deliberately no `push` trigger. The two migration jobs each carry one gate rule, keyed to the trigger that runs it (`setup` computes both with `tap.ci_triggers`, fail-closed to `true`). `from-zero` (`req-boot-schema-from-models-5`) runs on any event whose diff fires a from-zero trigger, and `gate` accepts its skip only where that output is `false`, nightly included: the nightly's diff against `main` is empty. `upgrade` (`req-boot-upgrade-parity-7`) runs on `schedule`, on `workflow_dispatch` and wherever the upgrade trigger fires, and `gate` fails its skip on any of those. | tap#791 (maintainer approval 2026-09-25: schedule yes, push no, the issue-filing job yes). Every PR runs against its merge ref, so each change was tested against main-plus-itself — what had no coverage was the interaction of merges and baselines drifting on main (a mypy baseline 80 vs 84 on `origin/main`). `owner-issue` is the one job outside `gate.needs`, held to exactly that shape by `tap/tests/test_product_lines_gate.py`. Its behaviour is unobserved until the first scheduled run: GitHub does not fire `schedule` on a PR, and a `workflow_dispatch` skips the job by design. |
| req-dev-validation-product-line-lanes-13 | The core contract is explicit | Implemented | `tap_plugins/tests/test_plugin_contract.py` runs for every installed plugin: manifest loads; declared models and edge types are registered; required `depends_on` are installed; migrations clean (`makemigrations --check`) and applied; GRIFT bundles import through `seed_plugin` and a plugin-typed node reads back through `services.get_node`; API router mounted under `/api/<label>/`; panel templates load; collector keys resolve. A non-applicable check skips with the reason. | Runs in `core_ci` over the fixture plugins (validation_sample carries the GRIFT round-trip). Carried over unchanged from the retired BOM lane (tap#638), where it also ran over the union. |
| req-dev-validation-product-line-lanes-14 | Every test is timed | Implemented | The `core_ci` test lane stores every test's duration by node id (pytest-split `--store-durations`, merged across `tap.lane_run`'s invocations) and keeps it as a `test-durations-<n>` artifact per shard (`test-durations-1` on one runner), red lane or green, when the instance's credential scan passed and a gitleaks scan of its test ids (one per line) found nothing; tests from files the tree scan allowlists are left out of both the scan and the artifact, so every id it publishes was scanned, and the file is rewritten from a checked map of id to seconds, so two runs diff by test id and a duration-balanced split of the lane has measured times. The artifact is advisory: a failed copy or upload warns and never fails the lane. | tap#1677. CI used to print only the 40 slowest (`--durations=40`), so a per-test rise below them could not be attributed. Test: `tap/tests/test_core_ci_durations.py`. |
| req-dev-validation-product-line-lanes-15 | The core_ci line can be sharded | Implemented | `core-ci.yml`'s `line` job takes `shard_list` (a JSON list, default `[1]`) and runs one shard per entry, each running its share of the tests chosen by pytest-split's `least_duration` over the `test-durations*` artifacts of main's latest green product-lines run started by a schedule, a dispatch or a push from this repository, never a pull request, whose code could write them (balanced by count when none exist, with a notice). Each shard uploads its own `test-durations-<n>`, cut to the tests it kept. Each shard also records which tests it collected and kept, as each node id's sha256, never the id, and `shard-check` proves the shards partition the collection. The gate needs every shard. `product-lines.yml` runs four shards (`[1,2,3,4]`) for pull requests, the nightly and a default dispatch, and a dispatch's `core_ci_shards` can choose another count; the release gate's callers keep `core-ci.yml`'s one-runner default. | ci-speed Q1 and Q2 (2026-12-06): sharding allowed, count from a measured trial. CS2 (2026-12-07): three, from the trial (start to gate: 1 runner 23.0 min; 2: 10.6-13.9; 3: 10.2-10.6, 3 of 3 green; 4: 7.1-8.5, red 3 of 3 on an order-dependent test, tap#1843). MK1 (2026-12-11): four once PR# 1884 - tap removed the order-dependent boot test; same head, run together: 3 shards 15.0 min start to gate, 4 shards 10.4, both green. Test: `tap/tests/test_core_ci_durations.py`. |

### Guard-System Meta-Integrity
----
RID: `req-dev-validation-meta-integrity`

Status: `Proposed`

The Map, the guards, and the ratchets are worth exactly what it costs to disable them. This requirement protects the validation system from being weakened — accidentally or intentionally — by the ordinary act of changing code. *Who guards the guards* is the whole subject, and its answer is layered: the in-repo mechanisms make tampering **loud**; only an out-of-band platform control makes it **blocked**.

**Threat model.** A gate can be neutralized many ways, easiest-to-catch to hardest: neuter a `check()` (make it `pass`); broaden an allowlist or loosen a pattern; delete a guard module (discovery drops it); land a real violation and its baseline line in one commit; or — the softest, highest-leverage target — **stop running the suite at all** by editing the runner (`tap/tests/test_guards.py`), the CI workflow, the gate scripts, or the pytest config. That last class dominates: it touches no guard, it removes them from the critical path, and it collapses every in-repo self-check at once (all of which fire only if the suite runs). A subtler variant disables the honesty meta-tests first, then everything downstream goes quiet.

**What already self-defends — but only while the suite runs.** Deleting a guard trips `test_spec_map_in_sync` (the generated Map no longer equals the committed block). A fabricated baseline line trips the ratchet's stale-entry tooth (`tap.ratchet.ratchet_ceiling` fails on `baseline − current`). A guard pointing at a non-existent requirement trips `test_guard_rid_resolves`. These make casual tampering loud — but none survive an edit to the runner or CI config, and none catch the violation-and-baseline-in-one-commit move (its added line is not stale).

**The seam (`-1`).** The enforcement *machinery* is separated from the *policy data* it consumes, and the two are governed by the **direction** a change moves, not merely by file type:

- **Machinery — review-always.** The harness and bases (`tap/guards/**` except `tap/guards/baselines/**`), the scanner engines (`tap/source_scan.py`, `tap/direct_write_coverage.py`, `tap/authz_coverage.py`, and every per-app / per-plugin `**/guards/**`), the ratchet core (`tap/ratchet.py`), the Map generator and declared-surface list (`tap/guards/report.py`, `tap/guards/surfaces.py`), the runner and the honesty meta-tests (`tap/tests/test_guards.py`), the CI/gate configuration (`.github/workflows/**`, `ci/terraform/**`, `scripts/gate*`, `scripts/promote*`), and the test configuration (`pyproject.toml`). **The allowlists and provenance vocabularies embedded inside guard modules are machinery too** — broadening one is a weakening move, so it correctly sits on the review-always side.
- **Self-safe directions — open.** Only two changes are safe *by construction*: a ratchet **baseline shrinking** (growth-by-fabrication is already forbidden by the stale tooth; genuine shrink is the goal), and a change that **adds coverage** (a new guard, a new declared surface, a new Map row). Everything that *removes* or *loosens* is a weakening move on the review-always side. The intuition that "the lists and maps grow and shift" holds for coverage-adding growth; it does **not** extend to growing an allowlist or an exemption set — that is loosening, and reviewed.

**Out-of-band anchor (`-2`).** No in-repo check can ultimately protect itself: the same push that weakens a guard can weaken its self-check. The regress terminates only at controls that live in the **platform's settings**, which a code push cannot edit:
- **Branch protection on `main`** — PRs only (no direct push), the guard/gate status check (the `gate` aggregator) required and non-bypassable, branch up-to-date.
- **Required status check** — because the required-check contract lives in repo settings, a workflow edit that drops the guard lane cannot self-authorize.
- **`CODEOWNERS`** over the machinery paths above, with **George as sole code-owner**, so any PR touching the machinery needs his explicit approval. Solo today, this still converts a casual, automated, or AI-actor change to the machinery into a deliberate, reviewed human act — the point under the [AI-integration posture](spec-ai-integration.md): an assistant that can *edit* a guard must not be able to *disable* one without a human in the loop.

**In-repo loud layer (`-3`).** Defense-in-depth that fails fast rather than quietly: a **guard-integrity guard** asserting the discovered guard set is a superset of a committed manifest (removing a guard fails until the manifest — machinery — is edited, which `CODEOWNERS` then gates) and that no `check()` is a trivial `pass`/`return True`. The existing honesty meta-tests are the rest of this layer. It is recursive by design: the harness and the meta-tests are themselves machinery, so weakening *them* is a machinery edit — loud in-repo, gated out-of-band.

**Named limits (`-4`, honest risk).** Stated, not implied:
- A repo **admin can bypass branch protection**. Trust ultimately reduces to the admin set; these controls make disabling a gate a deliberate, logged, reviewed act, not an impossible one. For the pre-customer / solo phase that is the right calibration.
- The **violation-and-baseline-in-one-commit** hole is not closeable by the ratchet alone; it lives on the reviewed side of the seam.
- The **self-protection regress** is real: any in-repo layer can be edited by whoever can merge; only the out-of-band anchor (`-2`) actually blocks, and only as far as the admin set is trusted.

| RID | Name | Status | Description | Failure it prevents |
| --- | --- | :---: | --- | --- |
| req-dev-validation-meta-integrity-1 | Machinery / data seam | Proposed | Enforcement machinery is review-always; only baseline-shrink and coverage-add are self-safe directions; embedded allowlists/vocabularies are machinery. | A weakening change (neutered `check()`, broadened allowlist, dropped guard) merging as if it were routine policy data. |
| req-dev-validation-meta-integrity-2 | Out-of-band anchor | Proposed | Branch protection + a required, non-bypassable guard status check + `CODEOWNERS` (sole owner: George) over the machinery paths. The trust anchor lives in platform settings a push cannot edit. `.github/CODEOWNERS` is authored (machinery paths → `@notgeorge`, baselines carved out as data); the branch-protection + required-check + require-code-owner-review **settings** are the remaining step (applied in the repo admin UI, not in-repo). | Disabling the gates by editing the runner/CI config, or merging a machinery change with no human approval. |
| req-dev-validation-meta-integrity-3 | In-repo loud layer | Implemented | The guard-integrity guard (`tap/guards/guard_integrity.py`): asserts the discovered guard set ⊇ the committed floor `tap/guards/guard_manifest.txt`, and that no discovered guard's `check()` is a no-op (`pass`/`return`/`...`/`assert True`) — the neutering the Map-sync meta-test cannot see. Recursively covers the harness (it floors itself). Proof: `tap/tests/test_guard_integrity.py`. Hard lint, no baseline. | A silent guard deletion or a gutted `check()` passing CI unnoticed. |
| req-dev-validation-meta-integrity-4 | Named limits | Proposed | Admin bypass, the violation-and-baseline-in-one-commit hole, and the self-protection regress are named, not implied. | A false sense that the gates are tamper-proof rather than tamper-evident-plus-gated. |

**Home and graduation.** This requirement lives here, in the guard system's own spec, because today it *is* validation-of-the-validators — protecting the guard system this spec owns — and it is right-sized (four sub-reqs). Its out-of-band anchor (`-2`) is the same server-side settings surface as [spec-cicd-hardening.md](spec-cicd-hardening.md) `req-cicd-branch-protection`, which now also carries the require-code-owner-review dimension this contract adds; the CI/pipeline deferred backlog is canonical there. Meta-integrity **graduates to its own spec** (a `spec-repo-integrity.md`, absorbing this family as its internal-tamper-resistance section) when it stops being "protect the guards" and becomes "protect the repository's integrity" — i.e. when commit signing / attestation, supply-chain provenance (`req-cicd-supply-chain-provenance`), or branch-protection-as-code (committed GitHub rulesets) enter scope. That trigger is a concrete event, not a vague size threshold; naming it here defers the ceremony without losing the thread.

## Prior Art

The guard/ratchet harness was built bespoke and reached its shape by convergent
evolution — it had never been put through the repository's own [prior-art-search
discipline](../CLAUDE.md) *after* the fixes went in. This section records the external
processes it matches, so a future guard models on a proven pattern rather than
reinvents. Three surveys (2026-07-21) ground four design axes; the callsite-identity
model's SARIF lineage is recorded separately in `spec-tap-callsite-identity.md`'s own
Prior Art section.

### Ratcheting baselines — freeze the debt, block the new

The [house convention](#known-broken-manifest) — a bounded, reviewed, in-repo manifest
that ratchets toward zero — is the established migration-linting pattern: PHPStan and
Psalm baseline files, RuboCop's `.rubocop_todo.yml`, ESLint `--max-warnings`,
TypeScript strict-mode migration, and the `betterer` tool all freeze an audited debt
set and fail only *new* violations. TAP's `CeilingRatchet` (keyed on a drift-proof
occurrence_key, never a line number) is this pattern shared across every bespoke
ratchet via [Reusable Ratchet Harness](#reusable-ratchet-harness).

### Resolution-dependent lint rules — resolve names, don't match strings

A rule whose correctness depends on *which* class a name refers to must not match by
bare class name (`req-tap-auth-policy-9-name-resolution`: `tap_auth.User` was flagged
only because the graph-managed `computing_core.User` shares the string — a false
positive whose only "coverage" of the line was the collision itself). The industry
answer is a **per-file import binder**: pyflakes' `ImportationFrom` binds a local name
to its source module by *parsing, not importing*; Ruff and Semgrep build exactly this
file-local binder and **deliberately stop there** — cross-module type inference
(Pylint/astroid's inference engine, CodeQL's global dataflow) is disproportionately
expensive and unnecessary when the origin is stated in the file's own `import` line.
TAP's `tap.source_scan.build_import_bindings` models pyflakes' binding, and — per the
security-posture fail-closed doctrine — keeps the conservative bare-name match wherever
resolution is ambiguous (star/relative import, local shadow), so a genuine graph write
is never dropped by a resolution gap.

### Interprocedural preconditions — make the property local, don't build a checker

"Caller must invoke X before Y" is an interprocedural dataflow property the harness's
local, structural guards cannot express (the 2026-07 finding: a zero-proof-of-possession
dev-import gate lived only in a docstring and was ignored at four call sites). The
endorsed fix is to *change the property's shape*, not buy a bigger analysis engine:
relocating the precondition into the callee makes gating **true-by-construction** and
locally checkable — a textbook instance of **"parse, don't validate"** (Alexis King)
and **"make illegal states unrepresentable"** (Minsky), with the **modular-Hoare**
rationale (the callee asserts its own precondition; a caller-side obligation the harness
cannot see becomes a callee-local invariant it can). The closest prior-art exemplar for
the problem *shape* ("Y is only safe if X happened upstream") is the Checker Framework's
**"Must Call"** checker and its **RLC#** port: even those dedicated engines avoid
whole-program dataflow and instead **re-localize** the property to method-boundary
annotations. The strictly-stronger ideal is a **capability/typestate token**
(hold-a-proof-to-call), which a dynamically-typed codebase cannot cheaply carry — so the
runtime gate-in-callee is the right substitute, backstopped by a cheap structural
*containment* guard (the dangerous symbol is importable only inside an approved
surface). Semgrep's documented inability to express statement sequencing confirms this
is an ordinary limitation, not a TAP-specific gap.

### Suppression escape hatches — scope them, and let stale ones rot loudly

An inline exemption (`# TAP-WRITE-COV: <reason>`) can be silenced by a **true but
orthogonal** reason (the annotation that explained why there was no `authorize()` while
the real risk was an unmentioned precondition). Two established defenses apply.
**Unused-suppression detection** — mypy `warn_unused_ignores`, Pylint
`useless-suppression`, ESLint `reportUnusedDisableDirectives` all fail a suppression
that no longer suppresses anything; TAP's `DirectWriteExemptionGuard`
(`req-tap-auth-policy-9-unused-exemption`) is this, tokenize-precise so a marker inside
a string literal is never mistaken for a live comment. **Obligation-scoped suppression**
— mypy's `# type: ignore[code]` requires naming the specific error, so an ignore for
code A cannot mask a later, different code B on the same line; a `# TAP-WRITE-COV[obligation]`
scoping plus a structured classification enum (the Coverity/SARIF `justification`
tradition) is the proposed next step, **deferred, not yet built**. No mainstream linter
enforces a *positive* "what makes this safe" argument — that is adapted from safety-case
engineering, not off-the-shelf tooling.

## Out Of Scope (v0)

- **Out-of-process real-worker integration (tiers 2–3).** Owned by `spec-tap-cares-task-backend.md` `req-tap-cares-task-backend-backlog-2`. Trigger: the persistent customer-hosted instance, or the strategy doc sequencing it sooner.
- **Broad per-flow correctness suite.** The gate is cold-boot-one-cycle plus the canary tier, not exhaustive integration. Trigger: a capability going "cold" (built, no longer in the daily assessment loop) earns a targeted integration test for *that* flow first.
- **Server-side CI (e.g. GitHub Actions).** ~~The pre-push gate is local for the solo window.~~ **Trigger fired early (2026-07-07), via a path not listed here: plugin eviction.** Once a plugin's source leaves the monorepo, a focused local stack cannot run its tests, so the local gate stops meaning "all plugins green" — an equivalent loss-of-trust to the "second contributor" trigger. Promoted to the then-current all-plugins lane, since superseded by [`req-dev-validation-product-line-lanes`](#per-product-line-ci-lanes) and the per-repository plugin nightlies (tap#638). As required, it stands up the existing compose image rather than reimplementing the environment. The "second contributor" path remains the trigger for the *fuller* PR-gated model (option A); the eviction-driven lane is the minimal server-side surface (option B).
- **Per-product-line CodeBuild lanes** — no longer out of scope: promoted to the active requirement [`req-dev-validation-product-line-lanes`](#per-product-line-ci-lanes) (Implemented), superseding the parked free-runner sharding. Artifacts authored (`ci/terraform/codebuild-runners/`, `.github/workflows/product-lines.yml`); CodeConnections app authorized + Terraform applied (account 180731181784); the then-current union + `samsite` lanes proven green (2026-07-08); the promote gate is now the `core_ci` line. GitHub's postponed-not-cancelled 2026 $0.002/min self-hosted charge is the standing tail risk.
- **Stage- and prod-validation.** Sibling specs and new Map rows when those environments exist. Trigger: the persistent customer-hosted instance inflection.

## Future

The deferral triggers above are deliberately concrete, not "later":

1. **Persistent customer-hosted instance.** The named inflection point: the system runs where the developer is not watching it. At that point dog-fooding stops being the safety net and the deferred tiers' demand signal has objectively fired — Shape-2/3 worker integration, the *fuller* server-side CI (PR-gated, option A), and stage/prod-validation siblings become warranted. (A narrow slice of server-side CI — the all-plugins lane, now superseded by the [per-product-line lanes](#per-product-line-ci-lanes) — was pulled forward early by plugin eviction; see Out Of Scope.)
2. **A capability going "cold."** The earlier, sharper trigger: the moment a flow leaves the daily assessment loop it loses its only coverage (dog-fooding). That specific flow is the first to earn a targeted integration test, well before the broader inflection.

Tier sequencing across this spec and `spec-tap-cares-task-backend.md` `req-tap-cares-task-backend-backlog-2` is currently forward-referenced (by that backlog entry) to a strategy doc that does not yet exist. Until it does, this Future section plus the [Validation Map](#validation-map) are the interim sequencing home; creating the strategy doc and migrating sequencing into it is itself a deferred item, not part of v0 of this spec.

## Status Vocabulary

Standard TAP states: `Proposed`, `Approved for Development`, `In Development`, `Implemented`, `Verified`, `Refactoring`, `Deprecating`, `Deprecated`, `Backlog`.
