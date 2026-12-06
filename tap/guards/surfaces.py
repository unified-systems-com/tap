"""Declared non-guard validation surfaces — the negative space of the Map.

The harness `Guard` subclasses are self-describing: `manage.py guards` generates
their Map rows straight from the code, so they can never drift. But TAP's validation
posture also includes surfaces that are *not* harness guards — behavioral tests that
need a live transaction/render/fork, the pre-push cold-boot gate, on-demand scripts,
and deliberately-manual or deferred procedures. A "print all guards" report that
showed only the guards would silently erase that negative space, and the whole point
of the Validation Map (`spec-dev-validation.md` `req-dev-validation-map`, esp.
`-map-2` Honest guard status) is that gaps are *visible*, not implied behind green.

So the generated Map is the union of two sources: the discovered guards, and this
hand-maintained list of everything else. Each entry still carries a `rid` that is
machine-checked to resolve to a real requirement (`test_declared_surface_rid_resolves`),
so a declared surface cannot point at a requirement that does not exist — the same
discipline the guards get, applied to the negative space.

Adding a *guard* never touches this file (discovery finds it). Adding a non-guard
surface — a new behavioral suite, a new gate step, a new manual procedure — adds a
row here, and that addition is the reviewable decision.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DeclaredSurface:
    """A validation surface that is not a harness `Guard` (the Map's negative space)."""

    #: Human-readable surface name (the Map's first column).
    surface: str
    #: The requirement it serves — machine-checked to resolve to a real requirement.
    rid: str
    #: When it runs, in the Map's cadence vocabulary.
    cadence: str
    #: Honest guard-status label (Map vocabulary).
    status: str
    #: What enforces it (test module / gate step / script) — the pointer, not a copy.
    enforced_by: str


# Ordered roughly by lifecycle: spawn/teardown, async delivery, health, the Gryphon
# executor-correctness ladder, the cold-boot gate steps, then per-commit behavioral
# suites. Rich "why" lives in each owning spec (references, not copies —
# `req-dev-validation-map-4`); this list is inventory + honest status.
DECLARED_SURFACES: tuple[DeclaredSurface, ...] = (
    DeclaredSurface(
        surface="GRIFT import known-answer corpus (the batch playground)",
        rid="req-grid-batch-corpus-runner",
        cadence="Per-commit (`pytest`, `-m batch_corpus`; in the fast lane)",
        status="CI-guarded",
        enforced_by=(
            "`tap_grid/batch_corpus/` scenarios run by `tap_grid/tests/test_batch_corpus.py` through the public "
            "`grift_import` surface — three truths compared: persisted state (rows, versions, spine, dimensions, "
            "typed fields, edge endpoints), the API report (result shape, counts) and provenance (event deltas, "
            "batch attribution), symbolic ids, the tombstone invariant after every scenario; the checker proven "
            "against corrupted runs on every layer (`test_batch_corpus_checker.py`), the oracle against the "
            "registry and a wrong hand answer (`test_batch_corpus_oracle.py`), metamorphic invariance "
            "(`test_batch_corpus_metamorphic.py`), two-writer schedules with both invariants "
            "(`test_batch_corpus_concurrency.py`)"
        ),
    ),
    DeclaredSurface(
        surface="Model versions applied by a migration",
        rid="req-grid-entity-model-version",
        cadence="Per-commit (`pytest`)",
        status="CI-guarded",
        enforced_by=(
            "`tap/tests/test_model_versions_applied.py`: an empty database of its own is migrated by Django's "
            "executor to the first migration of each core app that declares a chain, its catalog is written at "
            "each chain's floor, the apps are migrated to their last migration, every step must have been applied by "
            "the adapter in a migration of the chain's own app, and every type with a link must be at the version its chain arrives at; a break asks for "
            "no migration (rule 35). Run, not read: the source guard "
            "`tap.guards.model_version_applied` it replaced is removed"
        ),
    ),
    DeclaredSurface(
        surface="Write-path scenario matrix (the write matrix)",
        rid="req-grid-service-batch-matrix",
        cadence="Per-commit (`pytest`; in the fast lane)",
        status="CI-guarded",
        enforced_by=(
            "`tap_grid/write_matrix/` scenarios run by `tap_grid/tests/test_write_matrix.py` through the public "
            "`write_batch` and `grift_import` surfaces, each once under `TAP_GRID_WRITE_ENGINE=per_row` and once "
            "under `auto` from the same starting grid — three things compared: what every call reported, what every "
            "hook and receiver could read, and the rows left in every table, generated ids and write-time timestamps "
            "excepted; the reference run held to a hand-authored expectation and to a reference model that must agree "
            "with it at load; two-writer schedules ordered by a row lock (`test_write_matrix_concurrency.py`); the "
            "parallel-import and cancel scenarios held as data, each an expected failure until its requirement's "
            "surface exists (`tap_cares/tests/test_write_matrix_pending.py`)"
        ),
    ),
    DeclaredSurface(
        surface="Spawn-env health",
        rid="req-dev-multisession-smoketest-runtime",
        cadence="Per-spawn",
        status="Manual (CI-unguarded by design)",
        enforced_by="`spec-dev-multisession-smoketest.md` documented procedure",
    ),
    DeclaredSurface(
        surface="Wheel-cache seed integrity (verify-before-seed)",
        rid="req-cicd-supply-chain-provenance-2",
        cadence="Per-boot (entrypoint) + per-commit (`pytest`)",
        status="CI-guarded",
        enforced_by="`docker/seed_manifest.py` verify in `docker/entrypoint.sh` (fail-closed TAP-ABORT); `tap/tests/test_seed_manifest.py`",
    ),
    DeclaredSurface(
        surface="FIPS provider source integrity (digest + signature, both images)",
        rid="req-cicd-supply-chain-provenance-3",
        cadence="Per-image-build (`publish-images.yml` on main; local `scripts/dc build`)",
        status="CI-guarded (fail-closed at publish)",
        enforced_by=(
            "`docker/build-openssl-fips.sh`, run by the `ossl-builder` stage of BOTH shipped Dockerfiles: "
            "sha256 against the repo pin, then the detached PGP signature asserted to name the authorized "
            "PRIMARY fingerprint; the signature check runs unprivileged under `--no-new-privs` on read-only "
            "inputs and self-tests its own privilege drop. Honest scope: images build on main push, not on "
            "PRs, so a bad pin merges green and fails the PUBLISH — nothing ships, but the red arrives after "
            "the merge. #231 is the missing upstream-drift watch"
        ),
    ),
    DeclaredSurface(
        surface="OpenSSL FIPS pin currency (upstream re-assertion)",
        rid="req-fips-pin-currency",
        cadence="On demand (`scripts/verify-openssl-release`); scheduled run is OPEN",
        status="Manual (CI-unguarded by design, pending tap#231)",
        enforced_by=(
            "`scripts/verify-openssl-release`: re-checks the published sha256, the detached "
            "signature's presence, the signer's authorization AT THE RELEASE TAG, and that the "
            "committed key still exports the pinned primary — reading the pins FROM "
            "docker/build-openssl-fips.sh rather than restating them. Three-valued with distinct "
            "exit codes (0 holds / 1 changed / 2 NOT OBSERVABLE). Honest status: nothing runs it on "
            "a schedule, so the pins are only as current as the last manual run; CMVP certificate "
            "status is not observable at all. The bump path is the `bump-openssl-fips` skill"
        ),
    ),
    DeclaredSurface(
        surface="Declared out-of-band components scanned for vulnerabilities",
        rid="req-cicd-security-scanning-5",
        cadence="Nightly (`grype-nightly.yml`, 09:30 UTC; its own lane since tap#296)",
        status="CI-guarded (report-only)",
        enforced_by=(
            "`scripts/sbom/declared_cdx.py` emits an identity-only CycloneDX per supplemental; Grype "
            "scans it, `scripts/sbom/sarif_locate.py` stamps every result with the declaring manifest "
            "line (an SBOM scan has no file, and Code Scanning rejects a location-less SARIF — tap#294; "
            "`tap/tests/test_sbom_sarif_locate.py`), and the SARIF lands in code scanning under "
            "`grype-declared-<image>`. Grype and "
            "not Trivy because Trivy matches on purl-in-a-known-ecosystem and ignores `cpe`, which is "
            "the only identifier a self-compiled tarball can carry (measured: 0 findings vs 46). "
            "Honest status: report-only and deliberately unwaived — a finding needs the provider "
            "triage (`req-fips-pin-currency-7`) before it means anything, and nothing yet routes a "
            "finding to a human who is not looking at the Security tab (tap#231)"
        ),
    ),
    DeclaredSurface(
        surface="SBOM conformance (schema + minimum elements)",
        rid="req-cicd-sbom-11",
        cadence="Per-publish (publish-images `sbom` job, before the first-party `attest-sbom` job)",
        status="CI-guarded",
        enforced_by="`scripts/sbom/generate.py` fail-closed gates before attestation; `tap/tests/test_sbom_generate.py`",
    ),
    DeclaredSurface(
        surface="Release CVE gate (a version tag requires no fixable High/Critical)",
        rid="req-cicd-base-image-lifecycle-2",
        cadence=(
            "Per-release (`publish-release-tags.yml` `release-cve-scan`, before the version tag is created) and per "
            "release-PR update (`product-lines.yml` `release-pr-cve`, through `gate`)"
        ),
        status="CI-guarded (fail-closed at release)",
        enforced_by=(
            "Pinned Trivy (`--severity HIGH,CRITICAL --ignore-unfixed`, `.trivyignore` from the release "
            "commit) in a job with no write scope; the same scan of images built from the release-please PR's "
            "tree on every update of it, required by `gate` there (`req-boot-release-tagged-last-5`); `limit-severities-for-sarif` is required for the severity "
            "scope to reach SARIF at all (tap#824), held for every severity-scoped SARIF scan by "
            "`tap/tests/test_trivy_sarif_severity.py`; `scripts/release_cve_gate.py` splits findings from a "
            "scan that never ran, both blocking; `tap/tests/test_release_cve_gate.py`. The tip scan "
            "(`publish-images` `scan`, `trivy-nightly`) stays report-only by ruling."
        ),
    ),
    DeclaredSurface(
        surface="Release attestation gate (a version tag requires verified attestations)",
        rid="req-cicd-sbom-4",
        cadence="Per-release (`publish-release-tags.yml` `retag`, before the version tag is created)",
        status="CI-guarded (fail-closed at release)",
        enforced_by=(
            "`.github/workflows/publish-release-tags.yml` verifies provenance on the index digest and "
            "both SBOM predicates on every per-arch child, refusing the promotion on MISSING or NOT "
            "OBSERVABLE; `tap/tests/test_release_gates.py` asserts the ordering and executes the gate "
            "body against stubs (release-commit workflows cannot be exercised by PR CI — tap#525)."
        ),
    ),
    DeclaredSurface(
        surface="Release tagged last (a version's tag and GitHub release exist only after every release gate passed)",
        rid="req-boot-release-tagged-last-2",
        cadence="Per-release (`publish-release-tags.yml` `publish-release`, after `retag`)",
        status="CI-guarded (fail-closed at release)",
        enforced_by=(
            "`.github/workflows/publish-release-tags.yml`: `release-commit` refuses anything but a "
            "release-please merge that moves the version forward and whose tag is absent or already names it "
            "(a re-run), `publish-release` needs every gate job, alone holds `contents: write`, and makes the "
            "tag at the gated commit before publishing a release on it; "
            "`release-please-config.json` `skip-github-release` keeps release-please from tagging first; "
            "`tap/tests/test_release_tag_last.py` asserts the order and runs both jobs' bodies against stubs "
            "(tap#1683)."
        ),
    ),
    DeclaredSurface(
        surface="Attestation preconditions (push-to-registry has credentials in its job)",
        rid="req-cicd-sbom-4",
        cadence="Per-commit (`pytest`)",
        status="CI-guarded",
        enforced_by=(
            "`tap/tests/test_attest_preconditions.py` — static over `.github/workflows/*.yml`, because "
            "`publish-images` runs only on push to main, so PR CI cannot exercise the attest steps "
            "(tap#543: the signing split left the registry login in the job it split from and shipped green)."
        ),
    ),
    DeclaredSurface(
        surface="SBOM canary guard (TAP-specific truths)",
        rid="req-cicd-sbom-7",
        cadence="Per-publish (publish-images `sbom` job, before the first-party `attest-sbom` job)",
        status="CI-guarded",
        enforced_by="`scripts/sbom/generate.py` `check_canaries` before attestation; `tap/tests/test_sbom_generate.py`",
    ),
    DeclaredSurface(
        surface="Copied-image SBOM facts derived from the Dockerfile pin",
        rid="req-cicd-sbom-3",
        cadence="Per-commit (`pytest`) + per-publish (publish-images `sbom` job, before `attest-sbom`)",
        status="CI-guarded",
        enforced_by=(
            "`scripts/sbom/generate.py` `derive_copied_image_facts` — a copied-image component's "
            "version, source ref and purl are joined from the `COPY --from` pin that lands its path, "
            "and the JSON Schema plus the generator both refuse an entry that authors one of them "
            "(`tap/tests/test_sbom_generate.py`). Sits BESIDE the COPY --from reconciliation row, "
            "which checks paths only: for four uv releases that gate was cited as keeping the SBOM "
            "honest about versions, which it never was (tap#225)"
        ),
    ),
    DeclaredSurface(
        surface="Out-of-band COPY --from reconciliation (declare or sbom-allow)",
        rid="req-cicd-sbom-12",
        cadence="Per-commit (promote lane)",
        status="CI-guarded",
        enforced_by="`scripts/sbom/oob_detect.py --dockerfile` via `tap/tests/test_sbom_oob.py` (both shipped Dockerfiles vs their supplemental manifests)",
    ),
    DeclaredSurface(
        surface="Plugin release SBOM (identity + conformance gates)",
        rid="req-cicd-sbom-10",
        cadence="Per-plugin-release (plugin-release-sbom reusable workflow)",
        status="CI-guarded",
        enforced_by="`scripts/sbom/plugin_release.py` fail-closed gates before wheel/SBOM attestation; `tap/tests/test_sbom_plugin_release.py`",
    ),
    DeclaredSurface(
        surface="Teardown correctness",
        rid="req-dev-multisession-teardown-cleanup",
        cadence="Per-despawn",
        status="Manual (CI-unguarded by design)",
        enforced_by="`spec-dev-multisession-teardown.md` documented procedure",
    ),
    DeclaredSurface(
        surface="Async-delivery — tier 1 (transactional integrity)",
        rid="req-tap-cares-task-backend-transactional-integrity-1",
        cadence="Per-commit (`pytest`)",
        status="CI-guarded",
        enforced_by="`tap_cares` `TestTransactionalIntegrity`",
    ),
    DeclaredSurface(
        surface="Async-delivery — tiers 2–3 (worker/queue/lifecycle)",
        rid="req-tap-cares-task-backend-backlog-2",
        cadence="Deferred",
        status="Named, deferred",
        enforced_by="backlog — no fork/queue/lifecycle harness yet",
    ),
    DeclaredSurface(
        surface="Plugin compatibility floor (requires_tap)",
        rid="req-tap-plugin-extdev-compat-floor",
        cadence=(
            "Pre-boot (`python -m tap.preboot`) + author-time (`validate_plugin`) + plugin CI "
            "(`tap.ci_harness`) + plugin release (`python -m tap.compat_floor`)"
        ),
        status="CI-guarded",
        enforced_by=(
            "`tap.preboot._requires_tap_gate` (reject-at-boot, refusing an absent floor or one below "
            "`COMPAT_FLOOR`) + the `requires-tap` `validate_plugin` check + `tap.ci_harness` and "
            "`plugin-release-sbom.yml` refusing a floor below `COMPAT_FLOOR`; unit-guarded by "
            "`tap/tests/test_core_version.py`, `tap/tests/test_compat_floor.py`, `tap/tests/test_ci_harness.py` "
            "and `tap/tests/test_preboot.py`, exercised end-to-end by the cold-boot gate (grid_fixtures declares a floor)"
        ),
    ),
    DeclaredSurface(
        surface="Schema floor preflight (a pre-reset database is refused)",
        rid="req-boot-schema-floor",
        cadence="Per container start (entrypoint, before the road is chosen) + pre-push (`cold_boot_gate`)",
        status="CI-guarded units; fail-closed at boot",
        enforced_by=(
            "`manage.py check_schema_floor` (`tap_boot.schema_floor`) in `docker/entrypoint.sh` and the "
            "`cold_boot_gate` step `schema:migrate`; unit-guarded by `tap_boot/tests/test_schema_floor.py` and "
            "`tap/tests/test_schema_from_models_wiring.py`"
        ),
    ),
    DeclaredSurface(
        surface="Baseline fixture vocabulary present for core runs",
        rid="req-dev-validation-baseline-vocabulary",
        cadence="Per-commit (`pytest`, collection time)",
        status="CI-guarded",
        enforced_by=(
            "`tap.pytest_harness.pytest_collection_modifyitems` (fail-closed `UsageError` when a "
            "core run lacks `tap.plugin_testing.BASELINE_PLUGIN_SLUGS`); unit-guarded by "
            "`tap/tests/test_baseline_vocabulary.py`"
        ),
    ),
    DeclaredSurface(
        surface="Per-plugin repo CI (reusable workflow)",
        rid="req-tap-plugin-extdev-repo-ci",
        cadence="Per-push/PR in each plugin repo (thin caller → `workflow_call`)",
        status=(
            "CI-guarded, fail-closed since tap#365 (2026-09-09) — CONFORMANCE runs for all 16 plugin repos "
            "(structure + requires_tap floor, Django-free, ~15s) and REFUSES a plugin that ships no in-package "
            "`ci` boot record, so boot-and-test (the plugin's OWN shipped tests in a real stack, against core at "
            "the plugin's declared floor) can no longer be skipped by omission. Roll-out state: 1 of 16 repos ships "
            "the record (gryphon_playground); the rest are tap#365's per-repo PRs, red until they land. Measured "
            "2026-08-27: gryphon_playground ships 248 tests and 5 had rotted against a deliberate core change with "
            "nothing to catch it"
        ),
        enforced_by=(
            "`.github/workflows/plugin-ci.yml` — `validate_plugin --strict` (its `ci-record` check fails closed) "
            "against core checked out at the SHA `tap.ci_harness` resolves from the plugin's requires_tap floor, "
            "plus the boot-and-test job (`pytest --pyargs tap_plugin.<slug>` in a real compose stack — the "
            "plugin's `ci_fast`-marked tests first, during the boot, then the suite under pytest-xdist on one "
            "cloned test-DB template (req-tap-plugin-extdev-repo-ci-14); zero executed tests is red; both SHAs "
            "and the count in the job summary)"
        ),
    ),
    DeclaredSurface(
        surface="Plugin repository shell checked (per plugin repo, and org-wide)",
        rid="req-tap-plugin-validate-repo",
        cadence=(
            "Per-push/PR and nightly in each plugin repo (`plugin-ci.yml` `repo-scope`), once a caller's "
            "pin reaches it; nightly across the org (`unified-systems-com/org-bots` `fleet-conformance.yml`)"
        ),
        status=(
            "CI-guarded, not strict (Q85b) — a failed `repo-*` check fails the job, a warning (e.g. no "
            "CODEOWNERS) is only reported. Measured 2026-09-27 against core main: 19 of 24 fleet repos fail "
            "a check (10 pin `plugin-release-sbom.yml` to `@main`; 9 carry a hand-written nightly reporter "
            "that selects its issue by title), so each caller's CI goes red on the pin bump that brings the "
            "job until its finding is repaired. Before this, no workflow ran `--repo` at all"
        ),
        enforced_by=(
            "`python -m tap_plugins.validate_plugin <repo> --repo --json`, verdict from the `repo-*` checks "
            "(`tap_plugins/validate/repo.py`); `tap/tests/test_plugin_ci_workflow.py` pins the job's shape "
            "(no `--strict`, no scope beyond `contents: read`, PyYAML in `ci-tooling`)"
        ),
    ),
    DeclaredSurface(
        surface="Plugin dependency closure scanned for vulnerabilities (per plugin repo)",
        rid="req-tap-plugin-extdev-repo-ci-10",
        cadence="Per-push/PR and nightly in each plugin repo (`plugin-ci.yml` `scan-dependencies`)",
        status=(
            "CI-guarded, fail-closed on a fixable HIGH/CRITICAL or a scan that did not complete — once a "
            "caller's pin reaches it (tap#772). Unfixed advisories are reported, not gated. New advisories "
            "are caught at the next run (the nightly: ~24h), not continuously"
        ),
        enforced_by=(
            "`tap/dependency_snapshot.py --format cyclonedx` walks the plugin's own closure (stopping at "
            "sibling plugins) from the booted venv; pinned Trivy scans it in a job with no write scope; "
            "`scripts/release_cve_gate.py --gate plugin-closure` gives the verdict and `--check-waivers` "
            "holds the plugin repo's `.trivyignore` to one reason per entry; `scripts/sbom/sarif_locate.py "
            "--plugin-subdir` locates each result on the plugin's pyproject.toml; a `security-events: write`-only "
            "job uploads it on the plugin repo's default branch. `tap/tests/test_plugin_ci_workflow.py` pins the "
            "workflow's shape, including that no job holds `contents: write` (`req-tap-plugin-extdev-repo-ci-11`)"
        ),
    ),
    DeclaredSurface(
        surface="Plugin nightly against core main (per plugin repository)",
        rid="req-tap-plugin-extdev-repo-ci",
        cadence=(
            "Nightly, in each plugin and product repository (its own `nightly.yml` on a staggered cron, "
            "`harness_ref: main`); the shared recipe is core's reusable `plugin-nightly.yml` "
            "(req-tap-plugin-extdev-repo-ci-12)"
        ),
        status=(
            "Partially guarded — the only surface that re-runs plugin gates when CORE moves without a "
            "commit in the plugin repo (its demand signal was the 2026-08-09 pytest-9.1 incident): "
            "conformance plus the plugin's shipped suite against core `main`, red on 0 executed tests; the "
            "shared recipe files one owner issue in that repository on a red night. Coverage is per repository: tap runs no "
            "central sweep since tap's `nightly-plugins` workflow was retired with the union (tap#638), so "
            "a plugin repository without a `nightly.yml` has no coverage against core `main` at all"
        ),
        enforced_by=(
            "each plugin repository's `.github/workflows/nightly.yml`, calling core's reusable "
            "`plugin-nightly.yml` → `plugin-ci.yml`; `tap/tests/test_plugin_ci_workflow.py` pins the "
            "reusable nightly's shape"
        ),
    ),
    DeclaredSurface(
        surface="Scripted plugin release pre-release guard (release-plugin)",
        rid="req-dev-workspace-release",
        cadence="Operator-invoked at plugin release time (`scripts/release-plugin.sh`)",
        status="Built 2026-07-09 — refuses a red release; pure pin-bump core unit-guarded",
        enforced_by=(
            "`scripts/release-plugin.sh` runs `validate_plugin --strict` + the plugin suite "
            "in-container before tagging (refuse-on-red), then bumps consuming boot profiles via "
            "`tap.plugin_release`; the bump core is unit-guarded by `tap/tests/test_plugin_release.py`"
        ),
    ),
    DeclaredSurface(
        surface="Core PR lane: core + the fixture plugins (`core_ci`)",
        rid="req-dev-validation-product-line-lanes-8",
        cadence="CI (every PR, `product-lines.yml` `line` → `core-ci.yml` — THE PR gate since the union PR line was eliminated, tap#369/#374; REQUIRED via `gate`)",
        status=(
            "Gate-guarded — boots `boot/core_ci.boot.json` (grid_fixtures, gryphon_playground, validation_sample — "
            "fixtures only since tap#638) and runs the core suite + the plugin contract suite, with the Gryphon corpus "
            "`--require`d to execute; bounded by `tap/tests/test_core_ci_profile.py` (exactly the fixture plugins; a "
            "non-empty population seeding a fixture that declares GRIFT). "
            "Runs through `tap.lane_run`: the core walk and each installed plugin's suite as separate owners, "
            "membership from the boot record, per-owner execution in the job summary (tap#369)"
        ),
        enforced_by="`.github/workflows/core-ci.yml` `line`, called by `product-lines.yml` `line`; `tap/tests/test_core_ci_profile.py`",
    ),
    DeclaredSurface(
        surface="Release candidate passes core_ci (a version tag requires the core_ci line, cold-boot, from-zero and upgrade lanes)",
        rid="req-dev-validation-product-line-lanes-11",
        cadence=(
            "Per-release (`publish-release-tags.yml` `core-ci-line`, `core-ci-cold-boot`, `core-ci-from-zero` and "
            "`core-ci-upgrade`, before `candidate` and `retag`)"
        ),
        status=(
            "CI-guarded (fail-closed at release) — the same `core-ci.yml` definition every PR runs, on the "
            "release commit, untagged while it is gated; a tap release gates on core only, never on a product or "
            "a plugin union (tap#638)"
        ),
        enforced_by=(
            "`.github/workflows/core-ci.yml` (one definition, `lane` input; unknown lane fails in `lane-check`); "
            "`tap/tests/test_product_lines_gate.py` asserts the release calls all four lanes on the commit "
            "`release-commit` resolved, the upgrade from `previous-release`, and that `candidate`/`retag` need them "
            "(release-commit workflows cannot run on PR CI)"
        ),
    ),
    DeclaredSurface(
        surface="BOM inputs declared once (`tap/bom_inputs.py`): change-tier derives from it",
        rid="req-dev-validation-product-line-lanes-9",
        cadence="CI (every PR: `scripts/change-tier` classifies the diff through `tap.bom_inputs --classify`) + pytest guard",
        status=(
            "Guarded — `BOM_INPUTS` names every input that moves the booted artifact (records, uv.lock, pyproject, "
            "the image, compose, .env, the install code, a record's editable path); `tap/tests/test_bom_inputs.py` "
            "proves each declared input classifies `boot` (drop-one), that the boot's read set is declared, and that "
            "no workflow restores a uv cache across runs (tap#933; the old key hashed only `RESOLUTION_INPUTS`, "
            "which leaves out the image)"
        ),
        enforced_by="`tap/bom_inputs.py`; `scripts/change-tier`; `tap/tests/test_bom_inputs.py`; `tap/tests/test_change_tier.py`",
    ),
    DeclaredSurface(
        surface="Per-product-line CI lanes (free GitHub runners)",
        rid="req-dev-validation-product-line-lanes",
        cadence="Pre-push (promote-triggered `core_ci`) + CI (every PR; tier-gated — docs-tier diffs skip the lane, specs-tier and up run `core_ci`, req-dev-validation-product-line-lanes-7) + Nightly against `main` (`schedule`, 08:23 UTC; a red `gate` files one owner issue, req-dev-validation-product-line-lanes-12)",
        status="Gate-guarded — `core_ci` is the one line and the promote gate; the union PR line was eliminated 2026-09-10 (tap#369: it walked the core tree and never the plugin suites), the `samsite` product line left 2026-09-25, and the union itself was retired with tap#638 (each plugin and product repository proves itself against core `main` in its own nightly; a core change that rots one is caught there, not on the core PR). Ran on AWS CodeBuild until the measured ~9-min free-runner spike retired it (Terraform/account teardown pending, deliberately last)",
        enforced_by=(
            "`.github/workflows/product-lines.yml` (free `ubuntu-latest` runner: the `core_ci` line); "
            "`promote-to-main.sh` Step 2.6 opens the PR and blocks on `gate` (req-dev-multisession-ci-gate)"
        ),
    ),
    DeclaredSurface(
        surface="Assembled-instance health",
        # The PARENT requirement, not one ACID: this row now spans three projections of the
        # one health service — the per-commit unit tests, the per-spawn CLI gate
        # (req-tap-health-exposure-2) and the image's container check
        # (req-tap-health-exposure-6). It was keyed to req-tap-health-exposure-4 ("Unauth
        # Endpoint Parked"), which stopped describing the row the moment the container check
        # joined it.
        rid="req-tap-health-exposure",
        cadence=(
            "Per-commit (`pytest`) + per-spawn (`manage.py health --set readiness` gate) + "
            "per-120s in-container (the image's `HEALTHCHECK`, req-tap-health-exposure-6)"
        ),
        status=(
            "Partially guarded — CI-guarded units + per-spawn exec gate; full live cold-boot run Named, deferred. "
            "The container `HEALTHCHECK`'s DECLARATION is CI-guarded; its runtime behaviour (reaching `healthy` "
            "without flapping, flipping `unhealthy` on a stopped database) is NOT OBSERVED — it needs a built "
            "image and a live stack"
        ),
        enforced_by=(
            "`tap_health/tests/` + `spawn-session.sh` health gate + `tap/tests/test_container_healthcheck.py` "
            "(the `HEALTHCHECK` instruction's argv, parsed by the health command's own parser); folds into the "
            "cold-boot cycle"
        ),
    ),
    # NOTE: the Gryphon corpus validation surfaces (executor-stage/branch coverage, metamorphic
    # TLP, differential fuzzer, fuzz-campaign + findings ledgers) were RETIRED from core's Map on
    # eviction (2026-07-21): they are enforced by the `gryphon_playground` plugin's own tests
    # (now in its own repo), so the plugin owns those surfaces in its own validation story. The
    # Gryphon *engine* lives in core (tap_grid/gryphon); its corpus-driven coverage is a plugin
    # concern post-eviction.
    # The BOOT PREFLIGHTS (added 2026-08-27). Fail-closed checks a boot runs on itself,
    # before it mutates anything: the declared-secret and declared-credential contracts a
    # profile carries. They belong in the Map for the same reason the gates do — they are
    # the enforcement that keeps a class of failure out of the system, and a Map that
    # showed only static guards would imply that class is unguarded. Cadence is per-boot
    # (and, for the install half, per-spawn), so they are Gate-guarded, not CI-guarded:
    # CI exercises them only insofar as it boots.
    DeclaredSurface(
        surface="Boot preflight — declared population secrets (offline)",
        rid="req-boot-required-secrets",
        cadence="Per-boot (`manage.py boot`, before any population step) + author-time (offline-checkable from profile + envelopes)",
        status="Gate-guarded (fail-closed) — presence + kind for every entry an enabled step consumes; abort names `scope:key` + expected kind, never a value",
        enforced_by=(
            "`tap_boot/orchestrator.py::_preflight_required_secrets` (verdict persisted to the boot "
            "record's `abort.missing_secrets`); profile-level coherence rules in `tap_boot/profile.py`; "
            "`tap_boot/tests/` + the `/provision-secrets` skill as the named operator consumer"
        ),
    ),
    DeclaredSurface(
        surface="Boot gate — plugin data volume and directories",
        rid="req-tap-plugin-datadir-mount-gate",
        cadence="Per-boot (`manage.py boot`, the `plugin_data` phase directly after `posture`) + per-commit (`pytest`)",
        status=(
            "Gate-guarded (fail-closed) — a configured volume must pass the shared mount test (exists, not a link, "
            'on a different device from /, a real write); a "state" declaration with no volume aborts naming the '
            "plugin; an executes declaration must run a probe script. CI exercises it insofar as it boots with the "
            "compose volume; the noexec case is tested through a seam, not a real noexec mount"
        ),
        enforced_by=(
            "`tap_boot/orchestrator.py::_phase_plugin_data` → `tap_plugins.datadir.run_gate`, deciding with "
            "`tap/volume_mount.py::check_volume`; `tap_plugins/tests/test_plugin_data_directory.py`"
        ),
    ),
    DeclaredSurface(
        surface="Boot gate — file store volume, initialisation and recovery",
        rid="req-tap-files-mount-gate",
        cadence="Per-boot (`manage.py boot`, the `files` phase directly after `plugin_data`) + per-commit (`pytest`)",
        status=(
            "Gate-guarded (fail-closed) — a configured store root must pass the shared mount test and hold either "
            "nothing or this store's own OCFL storage root; an empty root is initialised and every object recovered. "
            "Live wherever the compose files set TAP_FILES_ROOT (req-tap-files-root-2); an independent OCFL "
            "validator is Backlog (req-tap-files-ocfl-validation)"
        ),
        enforced_by=(
            "`tap_boot/orchestrator.py::_phase_files` → `tap_files/boot.py::run_gate`, deciding with "
            "`tap/volume_mount.py::check_volume`; `tap_files/tests/test_store.py`"
        ),
    ),
    DeclaredSurface(
        surface="File store health probe",
        rid="req-tap-files-health",
        cadence="Per-commit (`pytest`) + per-spawn and per-120s in-container (the readiness set it joins)",
        status=(
            "CI-guarded units; non-critical — unhealthy when an enabled root fails the mount test or is not this "
            "store's initialised root, or when the store is off and a plugin requires it; never for quarantine"
        ),
        enforced_by="`tap_files/health.py::probe_files`; `tap_files/tests/test_check.py`",
    ),
    DeclaredSurface(
        surface="File store report-only check",
        rid="req-tap-files-check",
        cadence="On demand (`manage.py files check [--deep] [--json] [--strict]`, operator-run) + per-commit (`pytest`)",
        status=(
            "CI-guarded units (a seeded defect of every reported class); against a real store it runs only when "
            "an operator runs it — reports the store against itself and the grid, both directions, and the "
            "FILE_CONTENTS edges the grid cannot yet refuse (Issue# 1237 - tap); changes nothing"
        ),
        enforced_by="`tap_files/check.py::run_check`, `LocalBackend.survey`; `tap_files/tests/test_check.py`",
    ),
    DeclaredSurface(
        surface="Plugin data health probe",
        rid="req-tap-plugin-datadir-health",
        cadence="Per-commit (`pytest`) + per-spawn and per-120s in-container (the readiness set it joins)",
        status=(
            "CI-guarded units; non-critical — unhealthy when a declared directory or a configured volume is "
            "unusable, never for orphans, strays or size"
        ),
        enforced_by="`tap_plugins/datadir/health.py::probe_plugin_data`; `tap_plugins/tests/test_plugin_data_directory.py`",
    ),
    DeclaredSurface(
        surface="Boot preflight — collector credential liveness (live self-test)",
        rid="req-boot-obs-preflight",
        cadence="Per-boot (`manage.py boot`, after the offline lane, before population mutates)",
        status="Gate-guarded (fail-closed) — batch verdict; splits absent-secret (provisioning) from dead-credential (liveness), the distinction the self-test alone conflates",
        enforced_by="`tap_boot/orchestrator.py` preflight batch (collector self-tests); failing checks recorded per collector in the boot record",
    ),
    DeclaredSurface(
        surface="Boot preflight — declared install credentials (offline, enumerate-first)",
        rid="req-tap-plugin-arch-source-secret",
        cadence="Per-boot (pre-boot, head of the install stage) + per-spawn (host-side, `spawn-session.sh` Step 2.9b and the `--dev-plugins` derivation)",
        status="Gate-guarded (fail-closed) — every declared credential checked in ONE verdict before the first install or clone; checks BOTH resolver rules (filename for host tools, `scope`/`key` identity for the container) so a store that satisfies one and not the other fails host-side instead of aborting pre-boot minutes later",
        enforced_by=(
            "`tap/install_credentials.py` (the one derivation, stdlib-only/host-runnable), called by "
            "`tap/preboot.py::_install_plugins`, `tap/dev_workspace.py`, and `spawn-session.sh` (exit 3); "
            "`tap/tests/test_install_credentials.py` + the ordering tests in `test_preboot.py`/`test_dev_workspace.py`"
        ),
    ),
    DeclaredSurface(
        surface="Boot-profile preflight (record present before any container work)",
        rid="req-boot-bootstrap-samsite-rehome",
        cadence="Per-spawn (host-side, `spawn-session.sh` Step 2.9) + per-boot (container-side readers)",
        status="Gate-guarded (fail-closed) — a rehomed/absent profile fails in <1s naming the available ids and the pointer form, instead of a crash-looping entrypoint after the image pull",
        enforced_by=(
            "`tap/boot_naming.py::profile_not_found_message` (the one Python home, raised by both "
            "container-side readers) + its shell twin in `spawn-session.sh` Step 2.9"
        ),
    ),
    DeclaredSurface(
        surface="Cold-boot system cycle",
        rid="req-dev-validation-smoke-gate",
        cadence="CI (`product-lines.yml` `cold-boot` job boots `core_ci` on the `full` and `boot` tiers, REQUIRED via `gate`; tier-gated — docs/specs-tier diffs skip it, req-dev-validation-product-line-lanes-7) + optional local pre-push (`TAP_PROMOTE_LOCAL_BOOT_GATES=1`; automatic when the server gate is inactive)",
        status="Gate-guarded",
        enforced_by="`tap_boot/management/commands/cold_boot_gate.py`",
    ),
    DeclaredSurface(
        surface="Lean-boot core independence (import-leakage class)",
        rid="req-dev-validation-lean-boot",
        cadence="CI (`product-lines.yml` `lean-boot` job, REQUIRED via `gate`; tier-gated — docs/specs-tier diffs skip it, req-dev-validation-product-line-lanes-7) + optional local pre-push (`TAP_PROMOTE_LOCAL_BOOT_GATES=1`; automatic when the server gate is inactive)",
        status="Gate-guarded",
        enforced_by="`scripts/gate-lean` (isolated `tap_leanboot` stack, core-only venv; catches core→plugin-dep imports the full-venv cold-boot gate cannot)",
    ),
    DeclaredSurface(
        surface="Live-API property fuzz (schemathesis over the Ninja OpenAPI schema)",
        rid="req-dev-validation-api-fuzz",
        cadence="CI (`product-lines.yml` `api-fuzz` job, REQUIRED via `gate`; dedicated `core_dev` stack; full-tier only)",
        status="Gate-guarded — in the `gate` aggregator's `needs` (2026-08-11); findings fail the step, verdict deterministic via a pinned `--seed`",
        enforced_by=(
            "schemathesis (pinned version + pinned seed, `uvx`, runner-side) against the live booted API — "
            "two passes, no-5xx + schema-conformance: unauthenticated (the auth wall must reject, never crash) "
            "and authenticated (in-job boot auth phase + minted DB session + CSRF pair, 200-canary fail-closed); "
            "the reusable `.github/workflows/api-fuzz.yml`, called in gate posture; viewer-role differential is the named next rung"
        ),
    ),
    DeclaredSurface(
        surface="Live-API property fuzz — nightly exploration (random seed)",
        rid="req-dev-validation-api-fuzz",
        cadence="Nightly (`api-fuzz-nightly.yml`, cron `47 9 * * *` + `workflow_dispatch`)",
        status=(
            "Loud, off the promote path (since 2026-09-11; report-only before) — the same reusable `api-fuzz.yml` in "
            "exploration posture: random seed, deep example budget, `fail_on_findings: true` reds the run, which no "
            "gate consumes. The red is READ on the double-tap landing page, which renders every collected "
            "`github_core__github_actions_run` (event, conclusion, age) — a red nightly and a nightly that never ran "
            "are both visible there; nothing files an issue (operator ruling 2026-09-14, tap#439)"
        ),
        enforced_by=(
            "`.github/workflows/api-fuzz-nightly.yml` → `api-fuzz.yml` (seed empty/random, `max_examples: 200`) — "
            "discovers NEW bugs off the promote path so a fresh finding never blocks a merge; the triage steps live "
            "in the workflow file beside the flag: artifact → reproduce by seed → fix → bump the gate seed"
        ),
    ),
    DeclaredSurface(
        surface="Issue-link trailers (both roads to main)",
        rid="req-cicd-issue-link",
        cadence="Pre-push (`scripts/check-issue-link`, wired into `promote-to-main.sh`) + CI (`product-lines.yml` `dco` job)",
        status="Gate-guarded (enforcing from 2026-09-03, tap#327; server-required through the `gate` aggregator only since 2026-09-18 — before that the `dco` job went red and blocked nothing, tap#353)",
        enforced_by=(
            "`scripts/check-issue-link` (the range over origin/main carries a qualified `Closes:` / `Part-of:` / "
            "`No-issue:` trailer); `scripts/promote-pr-body` derives the PR body's `## Issues` lines from the same "
            "parser, so GitHub auto-links and auto-closes; the CI bot exemption is by authenticated PR identity from `tap/tap.pr-bots.json`, derived once in `scripts/pr_bot_identity.py` and shared with `scripts/check-dco` (`req-cicd-issue-link-6`)"
        ),
    ),
    DeclaredSurface(
        surface="DCO sign-off trailers (both roads to main)",
        rid="req-cicd-dco-signoff",
        cadence="Pre-push (`scripts/check-dco`, wired into `promote-to-main.sh`) + CI (`product-lines.yml` `dco` job)",
        status="Gate-guarded (enforcing since 2026-08-12, when CONTRIBUTING.md + DCO landed at the repo root as approved policy; server-required through the `gate` aggregator only since 2026-09-18 — before that the `dco` job went red and blocked nothing, tap#353)",
        enforced_by=(
            "`scripts/check-dco` (every non-merge commit added over origin/main carries "
            "`Signed-off-by`; the ONE exemption is a pull request whose AUTHENTICATED author is an approved bot identity — `scripts/pr_bot_identity.py`, never the commit's author string, which the committer sets, tap#335); the trailer itself is applied by `.githooks/prepare-commit-msg`"
        ),
    ),
    DeclaredSurface(
        surface="FIPS mode enforcement (declared vs actual)",
        rid="req-cicd-base-image-lifecycle-6",
        cadence="Per-boot (`docker/entrypoint.sh`)",
        status="Boot-gated (fail-closed)",
        enforced_by="`tap.fips` (`python -m tap.fips`): executes crypto and asserts a non-approved primitive is refused when TAP_FIPS_MODE=1 — proves the declared mode is enforced, never inspects files (D13/D15); TAP-ABORT on mismatch",
    ),
    DeclaredSurface(
        surface="Crypto Bill-of-Materials (every provider, not just OpenSSL)",
        rid="req-fips-crypto-bom-ci",
        cadence="Per-commit (`pytest`)",
        status="CI-guarded (fail-closed)",
        enforced_by="`tap.crypto_bom` (via `tap/tests/test_crypto_bom.py`): fingerprints every ELF artifact for crypto-provider signatures (Go/Rust `ring`/`aws-lc`/`libsodium`/bundled-OpenSSL/…) and fails on any provider not dispositioned VALIDATED / FIPS_MODE_UNVALIDATED_BUILD (the pin's derived state, D17) / out-of-boundary / unreached in `tap.crypto_providers` — catches the silent non-OpenSSL leak `tap.fips` cannot see (L17); scans the stack's installed environment (in CI, `core_ci`: core + the fixture plugins). A plugin's own providers are checked by its conformance (`req-fips-crypto-bom-conformance`) in its repository's CI",
    ),
    DeclaredSurface(
        surface="System FIPS-provider gate (core + all plugins, global)",
        rid="req-fips-crypto-bom-system-gate",
        cadence="Per-boot (`docker/entrypoint.sh`, when `TAP_FIPS_MODE=1`)",
        status="Boot-gated (fail-closed)",
        enforced_by="`python -m tap.crypto_bom --gate`: under FIPS mode, scans the assembled environment (core + every installed plugin) and TAP-ABORTs on any non-validated provider unless an OPERATOR `fips_waivers` entry (boot profile, mandatory reason) excuses it — a plugin cannot excuse itself (declare-vs-decide)",
    ),
    DeclaredSurface(
        surface="Per-plugin crypto posture (conformance)",
        rid="req-fips-crypto-bom-conformance",
        cadence="Per-plugin (`validate_plugin`; `--strict` in conformance CI)",
        status="Conformance-guarded (warn; strict→fail)",
        enforced_by="`tap_plugins.validate` `crypto-providers` check → `tap.crypto_bom.scan_plugin` (plugin tree + the installed files of its declared distributions) → `tap.crypto_bom.ci_record_verdict`: ONE verdict — the boot gate's classifier and waiver matching applied to the plugin's own `ci` record, so an unwaived non-validated provider (found, or declared with no observable artifact) warns here and fails `--strict` exactly where boot would TAP-ABORT; unobservable dependencies are named, never clean; the `fips-posture:` line feeds the CI summary (tap#377)",
    ),
    DeclaredSurface(
        surface="Migration completeness (`makemigrations --check`)",
        rid="req-dev-validation-smoke-gate",
        cadence="Pre-push (`cold_boot_gate` step `schema:makemigrations`)",
        status="Gate-guarded",
        enforced_by="`cold_boot_gate` step `schema:makemigrations`",
    ),
    DeclaredSurface(
        surface="Canary tier",
        rid="req-dev-validation-canary-tier",
        cadence="Pre-push + per-commit",
        status="Gate-guarded *(target)* — Named, deferred until implemented",
        enforced_by="blast-radius subset (target); not yet built",
    ),
    DeclaredSurface(
        surface="Web render smoke (login/landing)",
        rid="req-web-nav-chrome-read-free-3",
        cadence="Per-commit (`pytest -m smoke`)",
        status="CI-guarded",
        enforced_by="`tap_auth/tests/test_login_wall.py` (`@pytest.mark.smoke`)",
    ),
    DeclaredSurface(
        surface="Read-only search write detection",
        rid="req-grid-search-readonly.sec-6",
        cadence="Per-commit (`pytest`)",
        status="CI-guarded",
        enforced_by="`tap_grid/tests/test_search_readonly_guard.py`",
    ),
    DeclaredSurface(
        surface="Plugin report contract",
        rid="req-tap-plugin-arch-install-registry-3",
        cadence="Per-commit (`pytest`) + on every report build",
        status="CI-guarded",
        enforced_by="`tap_plugins/tests/test_report.py` (schema validation)",
    ),
    DeclaredSurface(
        surface="Git plugin pin integrity (author-time: tag names the pinned commit)",
        rid="req-boot-bootstrap-install-commit-pin",
        cadence="Per-PR (product-lines `pins` job, clean checkout) + per-commit (`pytest`, the checker itself)",
        status="Gate-guarded (fail-closed; forge-not-observable fails too) — tap's own `boot/` only; plugin in-package records are covered at AUTHOR time by the row below (493-D, tap#514), which checks the pair is present and well-formed without asking the forge",
        enforced_by="`python3 -m tap.git_pin --check boot/*.boot.json` in `.github/workflows/product-lines.yml` `pins` (in `gate`'s needs); `tap/tests/test_git_pin.py` (checker logic; deliberately NOT a glob of `boot/` — the test lanes stage released plugin records there, which gain `commit` per tap#493 sub-issue C)",
    ),
    DeclaredSurface(
        surface="Git plugin pin presence in a plugin's own `ci` record (author-time)",
        rid="req-boot-bootstrap-install-commit-pin",
        cadence="Per-plugin (`validate_plugin`, incl. `--strict` in the reusable plugin-repo conformance job)",
        status="Conformance-guarded (fail-closed) — closes the documented gap where a plugin's in-package record could pin a MUTABLE tag with no commit and pass every gate; pre-boot already reported this but `observe_continue` reports after the wrong code installed, which is detect-tier. Deliberately asks NO forge, so it runs offline and in a fork PR: it checks the pair is PRESENT and a 40-hex sha, while `tap.git_pin --check` remains the one surface that verifies the tag still NAMES that commit. The record's SELF entry, when its `rev` is a release tag, is exempt from presence, never from shape (a record in tag vX cannot carry the commit vX will name; Q62, tap#199)",
        enforced_by="`tap_plugins.validate.service._check_ci_record_content` (`ci-record` check) → `tap.git_pin.is_commit_sha` — the one sha validator, shared with `tap.plugin_release`; `tap_plugins/tests/test_validate_ci_record.py` covers missing, malformed, the self exemption (and that it is self-only), and a positive control that a non-git source is never asked for a commit",
    ),
    DeclaredSurface(
        surface="Git plugin tag drift at boot (moved/missing tag, unpinned entry)",
        rid="req-boot-bootstrap-install-commit-pin",
        cadence="Per-boot (pre-boot install) + per-commit (`pytest`)",
        status="Boot-reported (observe-continue security Flaw; never blocks — the pinned commit is what installs) — unit-guarded",
        enforced_by="`tap/preboot.py` `_check_git_pin` → `tap.git_pin.check_pin`; `tap/tests/test_preboot_commit_pin.py`",
    ),
    DeclaredSurface(
        surface="AI review (Unified AI Review harness)",
        rid="req-cicd-ai-review-ensemble",
        cadence="Per-PR (advisory comment on every PR incl. forks)",
        status="Advisory (non-blocking by design — Phase 1 of req-cicd-ai-review-graduation)",
        enforced_by="`.github/workflows/ai-review-capture.yml` + `.github/workflows/ai-review.yml` shims → SHA-pinned `unified-ai-review` reusable workflows",
    ),
)
