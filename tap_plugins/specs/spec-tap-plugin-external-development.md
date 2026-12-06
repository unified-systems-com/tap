# Plugin External-Development Contract

## Philosophy

TAP is opening plugin development beyond the core team. External developers will
clone the core TAP repository as a **development harness**, build plugins in their
own git repositories, validate and CI those plugins against a known-good core, and
release them as git tags that boot profiles pin. This spec is the canonical record
of the **contract** that makes that safe and repeatable: how a plugin declares the
core it targets, how conformance is checked before release, how per-repo CI runs,
how the core↔plugin wire contract versions independently of product versions, and
how release artifacts are trusted.

It is deliberately grounded in prior art. The compatibility model follows VS Code
(`engines.vscode`, reject-on-mismatch at install) and Terraform (a coarse plugin
*protocol* version negotiated at load, decoupled from product semver). The
conformance model follows Salesforce AppExchange / Grafana / Datadog `ddev` — ship
the developer the same admission checker the platform runs, so conformance
converges before submission rather than at a review wall. Per-repo CI follows the
GitHub `workflow_call` reusable-workflow pattern on free generic runners. Release
trust follows Terraform / Grafana / VS Code signed artifacts verified at install.
See the 2026-07-09 prior-art synthesis in the eviction thread for the full
comparison.

This spec **owns the five-requirement contract** and its build sequencing. The
implementing mechanisms extend their home specs (`spec-tap-plugin-manifest-v0.md` for
the manifest field, `spec-tap-plugin-validation.md` for the conformance checks,
`spec-cicd-hardening.md` for signing); this spec is the umbrella that names them as
one agreed set and records what is built now versus deferred.

## The development model (context)

The external-developer loop, for reference (the "plugin workspace"):

- **Harness** — a clone of the core TAP repository. It is present in full (specs +
  tests included — external agents need them); it is *not* git-installed as a
  package. Core is the harness, not a dependency.
- **Workspace** — the harness plus N editable plugin-repo checkouts (the ones being
  edited) plus the rest git-installed at pinned tags. A mixed editable+git boot
  profile runs against it (proven 2026-07-09: an 8-git + 4-editable profile booted
  healthy). Coupled cross-plugin changes check out both plugins editable in one
  workspace and release in dependency order — the same mechanism, not a special
  case.
- **Release** — push a tag; consuming boot profiles bump their pinned rev
  (substrate-first). Products (e.g. FedRAMP-20x, Teleport) live in *private* product
  repositories, segregated at the repo boundary, never in the shared dev kit.

The five requirements below are the machine-enforced edges of that loop.

## Goals

|    |              |                                                                 |
| :---: | ---       | ---                                                             |
| 1. | Fail-closed compatibility | A plugin that does not fit the running core is refused at boot with a legible message, never run-then-crash. |
| 2. | Self-service conformance | The developer runs the platform's own admission checker locally and in their own CI; green means shippable. |
| 3. | Reusable, pinned CI | One core-authored workflow runs a plugin repo's scoped validation against a known-good core on free runners. |
| 4. | Independent versioning | The core↔plugin wire contract versions on its own cadence, so core can iterate fast without churning every plugin's declared range. |
| 5. | Trusted artifacts | Release tags are signed and verified at install, closing the moved-tag / compromised-repo gap. |

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-plugin-extdev-compat-floor | [Compatibility Floor (`requires_tap`)](#compatibility-floor-requires_tap) | In Development | #1 — plugin declares a PEP 440 core-version range at or above TAP's compatibility floor (`COMPAT_FLOOR`, 0.6.0); boot, plugin CI and plugin release refuse an absent floor, a floor below it, or a mismatch. |
| req-tap-plugin-extdev-conformance | [Shippable Conformance Gate](#shippable-conformance-gate) | In Development | #3 — the existing `validate_plugin` checker is the admission gate the dev runs locally + in CI; add the compat check + release-gate framing. Build now. |
| req-tap-plugin-extdev-repo-ci | [Reusable Per-Repo CI](#reusable-per-repo-ci) | In Development | #4 — a `workflow_call` workflow in the core repo, pinned harness, scoped validation on free GH runners. Build now. |
| req-tap-plugin-extdev-protocol | [Grid-Plugin Protocol Version](#grid-plugin-protocol-version) | Proposed (Deferred) | #2 — a coarse wire-contract integer negotiated at boot, decoupled from product semver. **Pinned to the GitHub-org refactor** (CI/CD hardening); defining the contract surface rides that wave. |
| req-tap-plugin-extdev-signing | [Signed Release Artifacts](#signed-release-artifacts) | Proposed (Deferred) | #5 — signed tags / boot-record digests verified at install. **Pinned to the GitHub-org refactor** — signing identity is org-rooted; building it pre-org means rebuilding it. Cross-refs `req-cicd-supply-chain-provenance`. |

### Compatibility Floor (`requires_tap`)
----
RID: `req-tap-plugin-extdev-compat-floor`

Status: `In Development`

A plugin declares the range of core (`tap`) versions it supports, and boot refuses
to load a plugin whose declared range excludes the running core — before Django
starts the app, not deep in operation. The range's lower bound is at or above TAP's
compatibility floor: the oldest release TAP supports, declared once as `COMPAT_FLOOR`
in `tap/compat_floor.py` (0.6.0, the reset release of the 0.6.0 compatibility break).
A plugin that declares no range, or one whose lower bound is below the floor, is
refused at boot, by plugin CI and at plugin release, each naming what to declare.

#### Implementation

- **Declaration.** A new optional top-level manifest field `requires_tap` is a
  PEP 440 version specifier string (e.g. `">=0.1,<0.2"`), parsed with
  `packaging.specifiers.SpecifierSet`. It joins the manifest under
  `req-tap-plugin-manifest-v0-top`. The manifest schema still parses a manifest without
  it, and every road that loads, tests or releases a plugin refuses that manifest: nothing
  is inferred from an absent floor. This is the VS Code `engines.vscode`
  model. When the protocol version (`req-tap-plugin-extdev-protocol`) lands it joins
  `requires_tap` as a sibling top-level field, or both promote to a `[compat]`
  table at that time.
- **Core version source.** The running core version is
  `importlib.metadata.version("tap")` when core ships installed metadata, falling
  back to `[project].version` in `<REPO_ROOT>/pyproject.toml` (present in the
  cloned-core harness, where core is on the path but not pip-installed). A single
  helper resolves it; the fallback chain covers both the harness and a future
  packaged core.
- **Enforcement (reject-on-mismatch at boot).** A pre-boot gate in `tap/preboot.py`
  — a sibling to `_conformance_gate`, reading each plugin's shipped manifest the
  same import-free way (`_manifest_path_for` / raw `tomllib`) — parses each
  declared `requires_tap` and raises `PrebootError` (fail-closed, the TAP-ABORT
  path) if the running core version is not contained in the range. A malformed
  specifier is itself a hard failure. So is an absent field, a range with no single
  lower bound, and a lower bound below `COMPAT_FLOOR`
  (`tap.compat_floor.requires_tap_problem`, the one rule all three roads ask), each
  refusal naming the floor and what to declare.
- **The floor in CI and at release.** Plugin CI's harness resolution
  (`tap.ci_harness`, `req-tap-plugin-extdev-repo-ci-7`) refuses a `requires_tap` floor
  below `COMPAT_FLOOR`, and an override naming a release tag (`vX.Y.Z`, the nightly's
  release row `latest_ref`) below it; a branch or SHA override names no release and is
  not compared, which is how a plugin candidate is tested before the floor's release
  exists. The plugin release lane (`.github/workflows/plugin-release-sbom.yml`) runs
  `python -m tap.compat_floor --wheel <wheel> --slug <slug>` on the built wheel before it
  generates or signs anything, reading the manifest the wheel ships.
- **Author-time surface.** The conformance checker gains a `requires_tap` structure
  check (see `req-tap-plugin-extdev-conformance` / `req-tap-plugin-validate-compat`) that
  applies the same rule: absent, no single lower bound, or below `COMPAT_FLOOR` → fail, with
  or without `--strict` (Q90b, 2026-11-28); present-but-unsatisfied-by-the-harness-core
  → fail, so the developer sees a real mismatch at author time in their own harness.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-extdev-compat-floor-1 | Manifest Field | In Development | `requires_tap` is an optional top-level PEP 440 specifier string; malformed values are rejected at parse time. | Extends `req-tap-plugin-manifest-v0-top`. |
| req-tap-plugin-extdev-compat-floor-2 | Boot Refuses On Mismatch | In Development | A pre-boot gate raises `PrebootError` when the running core version is outside a plugin's declared `requires_tap`. | Fail-closed, not run-then-crash. |
| req-tap-plugin-extdev-compat-floor-3 | Core Version Resolved Robustly | In Development | Core version resolves from installed metadata, falling back to `pyproject.toml` in the cloned-core harness. | |
| req-tap-plugin-extdev-compat-floor-4 | Absent Or Below The Floor Is Refused | In Development | A plugin with no `requires_tap`, with a range that has no single lower bound, or with a lower bound below `COMPAT_FLOOR` is refused by the pre-boot gate (`PrebootError`), by plugin CI's harness resolution and by the plugin release lane, each naming `COMPAT_FLOOR` and what to declare. | `tap/compat_floor.py` (`tap/tests/test_compat_floor.py`), `tap/preboot.py` `_requires_tap_gate` (`tap/tests/test_preboot.py`), `tap/ci_harness.py`, `plugin-release-sbom.yml`. Was "Absent Is Allowed In v0" until the 0.6.0 compatibility break. The conformance checker's `requires-tap` check applies the same rule (`req-tap-plugin-validate-compat-1`, Q90b). |

### Shippable Conformance Gate
----
RID: `req-tap-plugin-extdev-conformance`

Status: `In Development`

The developer runs TAP's own plugin admission checker — the same one CI and the
PR-back review run — so conformance converges before submission. The checker
already exists (`spec-tap-plugin-validation.md`: `validate_plugin`, three levels,
standalone CLI + management command, JSON schema). This requirement frames it as
the external-developer conformance gate and closes the remaining gap.

#### Implementation

- The conformance gate **is** the existing `validate_plugin` capability. It ships in
  `tap_plugins/` (core), so a cloned-core harness carries it to every external
  developer at no extra cost.
- **Gap closed now:** a `requires_tap` structure check (`req-tap-plugin-validate-compat`)
  is added to the `structure` level so a declared compat floor is checked at author time
  (absent or below `COMPAT_FLOOR` fails, the rule boot applies),
  and the reusable CI (`req-tap-plugin-extdev-repo-ci`) invokes
  `python -m tap_plugins.validate_plugin --strict` as its conformance step. The
  standalone `structure` level needs no Django, so it runs in a bare checkout;
  `loads`/`runs` run in the booted harness.
- **Framing:** "conformance" is the union of the existing checks (identity
  coherence, declared dependencies, manifest structure, icons, service-layer
  smoke) plus the compat floor. No parallel second checker is introduced —
  `req-tap-plugin-validate-codepaths` (no divergent validation logic) still holds.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-extdev-conformance-1 | Ships In Harness | Implemented | The checker lives in `tap_plugins/` and travels with a cloned-core harness. | Already true. |
| req-tap-plugin-extdev-conformance-2 | Compat Check Added | In Development | The `structure` level checks `requires_tap` (absent, no single lower bound or below `COMPAT_FLOOR` → fail; declared-but-unsatisfied → fail). | New: `req-tap-plugin-validate-compat`. |
| req-tap-plugin-extdev-conformance-3 | CI Runs It Strict | In Development | The reusable per-repo CI runs `validate_plugin --strict` as its conformance step. | Wired by `req-tap-plugin-extdev-repo-ci`. |
| req-tap-plugin-extdev-conformance-4 | Single Source Of Truth | Implemented | Conformance reuses TAP's real validation codepaths; no divergent second checker. | `req-tap-plugin-validate-codepaths`. |

### Reusable Per-Repo CI
----
RID: `req-tap-plugin-extdev-repo-ci`

Status: `In Development`

A single reusable GitHub Actions workflow, authored in the core repository, that a
plugin repository calls to validate itself against a known-good core on free
generic runners — the same validation entrypoint that runs locally.

#### Implementation

- **Shape.** `.github/workflows/plugin-ci.yml` with `on: workflow_call`. A plugin
  repo's own CI is a thin caller:
  `uses: unified-systems-com/tap/.github/workflows/plugin-ci.yml@<sha>`, passing its plugin
  slug(s) and boot profile as inputs. This is the GitHub reusable-workflow pattern, pinned by
  commit SHA: a tag is re-pointable by whoever controls it, so the validation logic that runs
  would not be the logic the caller reviewed (`-9`; the conformance checker holds every caller
  to it — `req-tap-plugin-validate-repo`). An earlier draft of this bullet said `@<tag>` and
  called it the float-forward-major-tag pattern, which contradicted `-9` in the same
  requirement and the SHA pins every caller actually carries.
- **The floor decides the harness.** A plugin PR is tested against core checked out
  AT the lower bound of the plugin's declared `requires_tap` — the tap release tag
  `v<floor>`, resolved to its commit SHA by `tap.ci_harness` — because a harness above
  the floor does not prove the floor; a plugin that wants a newer core narrows its claim
  by raising the floor. No floor, or a floor that is not a released core, fails the run
  with the reason (ruled by Codex review of tap#365, 2026-09-09). The `harness_ref`
  input survives only as an explicit override — the nightly's `main` (a compatibility
  *forecast*, a different question from the PR's *proof*) and debugging — never as a PR
  default. Reciprocal of the core's own lanes, which own full-set truth; this lane owns
  *one external plugin against the core it claims*.
- **Two pins, independent.** The caller pins the WORKFLOW (`plugin-ci.yml@<sha>` — which
  validation logic runs) and the plugin's manifest pins the HARNESS (`requires_tap` —
  which core it runs against). Bumping one never moves the other: the workflow checks its
  own tooling out at `job.workflow_sha` (the reusable workflow's own commit; `github.workflow_sha` is the caller's), resolves the floor and RUNS THE VALIDATOR from
  that tooling (so a new check is in force the day it ships, not the day a floor catches up
  with it — Grok's finding on PR# 373 - tap), then checks the harness out at the floor's
  SHA and boots it. The harness contributes the one fact that is its own: its version, passed
  to the validator as `--core-version` so the floor is checked against the core that boots.
- **The summary is the evidence.** Every run writes the resolved core SHA (and whether it
  came from the floor or an override), the plugin SHA and the number of tests executed to
  the job summary; a boot-and-test run that executed zero tests is red — a green with
  nothing run is the presence-is-not-correctness failure in lane form.
- **Scoped validation.** The workflow: (1) checks out the caller's plugin, resolves the
  harness from its floor, checks core out there; (2) runs `validate_plugin --strict` on the
  plugin (structure, Django-free — fast, no boot) — which FAILS CLOSED when the plugin ships
  no in-package `ci` boot record (`req-boot-bootstrap-ci-record-6`; the deprecated
  `boot_profile` input is handed to the validator as `--ci-record` so a plugin mid-migration
  stays green while it moves the file); (3) boots the plugin's `ci` record with self flipped
  editable and runs the plugin's own in-package tests + boot-verify (`loads`/`runs`
  conformance). It does **not**
  run the full gryphon corpus — that is the heavy integration path (CodeBuild),
  never external. Free runners only.
- **A plugin's migrations must match its models, on every road** (`-18`; ruled Q57a,
  2026-11-23, Issue# 1284 - tap). Every database plugin CI builds is built from the models
  except the nightly's from-zero row, so a plugin whose models moved, or whose `BaseModel`
  moved under it in a core release, passes its whole suite with no migration for the change,
  and a real install's `migrate` is the first to find out. After the boot is healthy,
  boot-and-test asks Django directly: `makemigrations <labels> --check --dry-run -v 3` over
  the plugin's own app labels, read from the booted registry (every app at
  `tap_plugin.<slug>` or below it; none found fails closed), never its dependencies, whose
  missing migration is not this PR's to write.
- **The repository shell is checked on every run.** A `repo-scope` job runs
  `validate_plugin --repo` over the WHOLE caller repository (not `plugin_subdir`) — the
  checks `req-tap-plugin-validate-repo` defines: CODEOWNERS, the `ci`/`nightly` lanes, the
  pins on core's reusable workflows, the calling job's grant, the nightly's shape and the
  waiver ledger. It runs **without `--strict`** (Q85b: never `--repo` with `--strict` in a
  gate, because a missing CODEOWNERS is a warning under the current policy): warnings are
  reported as annotations and in the job summary, and a failed `repo-*` check fails the job.
  Only the `repo-*` checks decide it — `--repo` also re-runs the package's structure checks,
  which the conformance job already owns strict against the harness's core version. It is
  its own job so a red names the shell rather than the package and holds back nothing else.
  Before this job, no workflow anywhere ran `--repo`: core's central sweep was retired with
  the union (tap#638), so a plugin repository that dropped its nightly went red nowhere. Every
  caller picks the job up when its `plugin-ci.yml` pin moves. The `ci-tooling` group carries
  PyYAML for it: without a parser the pin and nightly-shape checks fail as inconclusive
  (`req-tap-plugin-validate-repo-6`). Across the whole org, the same checks also run on a
  schedule from `unified-systems-com/org-bots` (`fleet-conformance.yml`), which discovers
  plugin repositories by name the way the retired sweep did — so a repository whose own CI
  never runs, or whose pin predates this job, is still measured.
- **The plugin's own dependency closure is scanned, and nothing in plugin CI can write
  code.** A plugin repo has no lockfile (tap#664 explains why it must not grow one), so the
  boot is the manifest: boot-and-test walks the plugin's OWN closure out of the venv the boot
  resolved — stopping at sibling plugins, which own their repos and their findings — into a
  CycloneDX document, with the workflow's own walker (`tap.dependency_snapshot --format
  cyclonedx`, from `job.workflow_sha`, so the floor's age does not decide it). A read-only
  job scans it with the same pinned Trivy and flags as core's release gate and FAILS THE RUN
  on a HIGH/CRITICAL with a fix available, unless the plugin repo's root `.trivyignore`
  waives the id under a reason comment; every finding goes to the job summary. A separate job
  holding only `security-events: write` uploads the report to the caller's code scanning, and
  only for the plugin repo's own default branch (push or schedule). **No job holds
  `contents: write`** (ruling, George 2026-09-25, Q20: "i'm leery to give write permissions to
  anything"), which retired the dependency-graph submission tap#664 introduced. The trade is
  stated rather than hidden: a newly published advisory is caught at the next nightly
  (~24h), not by Dependabot's continuous matching — and Dependabot matched nothing in a plugin
  repo before the submission existed, because there was no manifest for it to read. The
  product-level lock is tap#380, a separate design.
- **Local parity.** The same steps are invocable locally (the validate CLI + a boot
  profile), so a developer's laptop and their CI agree.
- **Credentials.** Private sibling plugins that the profile git-installs resolve
  through the read-only `github-plugins-ro` PAT, never the write-capable
  CodeConnections app.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-extdev-repo-ci-1 | Reusable Workflow | In Development | Core ships a `workflow_call` workflow a plugin repo invokes with `uses:`. | |
| req-tap-plugin-extdev-repo-ci-2 | Pinned Harness | In Development | The workflow tests against core checked out at ONE commit SHA recorded in the run summary — the plugin's floor (-7) or an explicit override — never a moving ref. | Reproducible, known-good. |
| req-tap-plugin-extdev-repo-ci-3 | Scoped, Free Runners | In Development | Validation is scoped to the caller's plugin set on free generic runners; no full corpus. | CodeBuild stays internal. |
| req-tap-plugin-extdev-repo-ci-4 | Conformance Step | Implemented | The workflow runs `validate_plugin --strict` as a step. | `.github/workflows/plugin-ci.yml` `conformance` job; observed green on every plugin repo's CI (e.g. PR# 87 - tap-plugin-github-core, 2026-09-09). |
| req-tap-plugin-extdev-repo-ci-5 | Local Parity | In Development | The same validation entrypoint runs locally. | |
| req-tap-plugin-extdev-repo-ci-6 | Fails Closed Without A CI Record | Implemented | A plugin that ships no `tap_plugin/<slug>/boot/ci.boot.json` (and names no deprecated `boot_profile`) fails the conformance step with a message naming the record path and `req-boot-bootstrap-ci-record`; boot-and-test is never silently skipped. | `tap_plugins.validate.service._check_ci_record` (warning; `--strict` → failure), `tap_plugins/tests/test_validate_ci_record.py`; the workflow passes `--strict` and routes `boot_profile` to `--ci-record`. |
| req-tap-plugin-extdev-repo-ci-7 | The Floor Decides The Harness | In Development | A plugin PR's harness is core at the SHA of tag `v<lower bound of requires_tap>`; no floor, a floor below `COMPAT_FLOOR`, or an unreleased floor fails with the reason; `harness_ref` is an override for the nightly (`main`, and the release row) and debugging only, and a release-tag override below `COMPAT_FLOOR` fails too. | `tap/ci_harness.py` (`tap/tests/test_ci_harness.py`); the workflow resolves it in the conformance job and both jobs check core out at that SHA. Observation on a plugin PR pending — no TAP plugin declares `requires_tap` yet (tap#365 sub-issues). |
| req-tap-plugin-extdev-repo-ci-8 | The Summary Is The Evidence | In Development | Every run's job summary records the resolved core SHA and its source, the plugin SHA and the executed test count; a boot-and-test run with zero executed tests is red. | Workflow summary steps; observation pending the first plugin PR on the new workflow. |
| req-tap-plugin-extdev-repo-ci-9 | Two Pins, Independent | In Development | The workflow pin (`plugin-ci.yml@<sha>`) and the harness pin (`requires_tap`) move independently; the workflow's own tooling is checked out at `job.workflow_sha`. | Documented above; observed when the first caller bumps one without the other. |
| req-tap-plugin-extdev-repo-ci-10 | Own-Closure Vulnerability Gate | In Development | boot-and-test walks the plugin's own dependency closure (stopping at sibling plugins) from the booted venv into a CycloneDX document using the workflow's own walker; a job with no write scope scans it with Trivy and fails the run on ANY HIGH/CRITICAL — with or without a fix available — that the plugin repository's root `.trivyignore` does not waive, on every event including a pull request. Every waiver sits directly under a reason comment, or the run fails. Every finding, at every severity, is written to the job summary. A scan that did not complete fails the run (NOT OBSERVABLE), never passes it. | `tap/dependency_snapshot.py` (`--format cyclonedx`), `scripts/release_cve_gate.py` (`--gate plugin-closure`, `--check-waivers`, `--markdown`); `tap/tests/test_dependency_snapshot.py`, `tap/tests/test_release_cve_gate.py`, `tap/tests/test_plugin_ci_workflow.py`. DIVERGES from the release road, deliberately: that gate keeps `--ignore-unfixed` because a base-image closure is OS packages we do not pick and cannot patch, where no fix available means no lever exists (zlib CVE-2026-85091, tap#491, `req-cicd-base-image-lifecycle-2`, ruling 2026-09-17, unchanged). A plugin's own Python closure is packages we chose, where an unfixable HIGH almost always still has a lever — pin around it, drop it, swap it — and the flag is what stops anyone considering one. Ruling George 2026-09-26 (Q94d/Q94e), replacing the inherited default this row previously recorded as awaiting confirmation. tap#772. |
| req-tap-plugin-extdev-repo-ci-12 | The Nightly Is Inherited, Not Copied | In Development | Core publishes `plugin-nightly.yml`; a plugin repository's `nightly.yml` is a thin caller of it, carrying only what cannot move (the `schedule` trigger and its staggered cron, the slug, the optional informational release ref, the pin, the grant). It runs the `main` row against core `main`, an informational row against a release (every night since `req-tap-plugin-extdev-repo-ci-16`), and ONE owner-issue job that files a single issue on a red and closes it on the next green. That job identifies its issue by a hidden body marker it wrote AND the authoring bot — never by title; passes an explicit `--limit` and FAILS when the listing hits it; and carries a `concurrency` group keyed on the calling repository. Its only write scope is `issues: write`, on that job alone. | The owner-issue job was the one part of the nightly written by hand per repository, so when three defects were found in it (2026-09-26) there were 15 copies and no way to fix them once. Title matching is the severe one: the title is not the bot's to own, so a stranger's issue could be closed or commented on by it. Settles `tap#367` without any org-wide issue-write token — the write is the caller's own `GITHUB_TOKEN`, in its own repository. |
| req-tap-plugin-extdev-repo-ci-11 | No Write To Code | In Development | No job in `plugin-ci.yml` holds `contents: write`. Its only write scope is `security-events: write`, on one job that runs no plugin code and checks nothing out, and that uploads the scan's SARIF (every result located on the plugin's `pyproject.toml`) to the caller's code scanning only when the caller is the plugin repository itself, on a push to its default branch or on a schedule — never on a pull request. Every caller grants `contents: read` and `security-events: write` on the job that calls the workflow, because GitHub validates a called workflow's grants at startup even for a job whose `if:` is false. | Ruling George 2026-09-25 (Q20). Supersedes the dependency-graph submission (tap#664), whose `contents: write` job put `startup_failure` on every caller that had not granted it (tap#772, tap#796). `scripts/sbom/sarif_locate.py --plugin-subdir` (tap#294's locator); `tap/tests/test_plugin_ci_workflow.py`. |
| req-tap-plugin-extdev-repo-ci-13 | The Repository Shell Is Checked | In Development | `plugin-ci.yml` runs `validate_plugin --repo` without `--strict` over the whole caller repository, in a job of its own holding no scope beyond `contents: read`; warnings are reported, and any failed `repo-*` check fails that job. | Q85b: `--repo` never with `--strict` in a gate. `tap/tests/test_plugin_ci_workflow.py` pins the job's shape. On the day it shipped, 19 of 24 fleet repositories failed at least one `repo-*` check, so a caller's pin bump turns its CI red until the finding is repaired. |
| req-tap-plugin-extdev-repo-ci-14 | Fast Set First, Suite In Parallel | In Development | boot-and-test runs the tests a plugin marks `@pytest.mark.ci_fast` before its suite, as soon as pre-boot has installed the plugins and while the boot's `migrate` is still running, and a failure there fails the job without running the suite; a plugin that marks none skips the fast set as a no-op, never a failure. The suite then runs under pytest-xdist (`test_workers`, default `auto`) with every worker cloning one test-DB template that was migrated in the background during the boot. `test_workers: "0"`, or a harness without xdist or `scripts/build-test-template`, runs the suite serially as before. The zero-executed rule (-8) counts the suite alone, and the job summary records the fast-set result and the suite mode. | Ruling George 2026-11-17 (aws-build Q70c). Motivation: aws_core run 44008279359 (2026-11-17) — 17,835 tests serially in 33m37s, of which 10.5 minutes were the test DB's migration before the first test and ~15 minutes were DB tests; a one-line botocore drift failure in a DB-free test surfaced at minute 58 of the job. `.github/workflows/plugin-ci.yml` steps `Wait for pre-boot to install the plugins`, `Start the test-DB template build (background)`, `Fast set (ci_fast) — fail early`, `Run the plugin's in-package tests`; `tap/tests/test_plugin_ci_workflow.py`. The `ci_fast` marker is registered in core's pytest configuration; a plugin whose floor predates it sees an unknown-marker warning, not an error. |
| req-tap-plugin-extdev-repo-ci-15 | The Published Image, Verified, Before A Build | In Development | boot-and-test loads the web image core publishes for the harness SHA (`ghcr.io/unified-systems-com/tap-web:sha-<short>`, publish-images.yml) instead of building it, when and only when: the harness repository is `unified-systems-com/tap`; the harness SHA is a full commit SHA; the harness Dockerfile defaults to `TAP_FIPS=1`, the only posture published; and the SLSA provenance of the index digest, hashed from the manifest bytes the registry served, verifies as signed by `publish-images.yml` on `refs/heads/main` at exactly the harness SHA on a GitHub-hosted runner. The image is pulled by that digest and tagged `tap-web:ci`. Any other outcome, including a verification that cannot run, builds the image exactly as before and never fails the job; the job summary records which road was taken and why. No secret is written into the tree before the image exists, since the build context is the whole tree. Callers grant nothing new: the package and its attestations are public. | Ruling George 2026-11-17 (aws-build Q78c). Motivation: aws-core-tap run 44008279359 spent 10m23s building the image on a cold cache (the OpenSSL FIPS stage 5m11s on the critical path, 70s loading into the daemon, 3m33s exporting the GitHub Actions cache); the same harness SHA on a warm cache took 1.5 to 2.3 minutes (runs 44071315733, 44078267970, 44078525710). The Actions cache is per repository and per branch, so every plugin repository and every first run on a branch starts cold, and aws-core-tap's stood at 11.0 GB against the 10 GB eviction limit; the registry `buildcache-amd64` holds core main's tip only. Every release tag v0.1.0 to v0.3.4 has a `sha-<short>` image; v0.1.2's was backfilled, so its certificate names another commit and it builds. Measured pull plus verification of the v0.3.1 image: 37s. `.github/workflows/plugin-ci.yml` step `Pull the published web image for the harness SHA (provenance-verified)`; `tap/tests/test_plugin_ci_workflow.py`. |
| req-tap-plugin-extdev-repo-ci-16 | The Newest Release Is Tested Every Night | In Development | `plugin-nightly.yml` runs its release row every night. With no `latest_ref` from the caller, a job with no permissions resolves core's newest release tag, lets it through only as `vX.Y.Z`, and the row runs `plugin-ci.yml` with that tag as the harness. The row stays informational: a red is reported in the run and in the owner issue's comments, and never files or closes an issue by itself. | A plugin's pull-request checks run at its declared floor and its nightly at core `main`, so nothing tested a plugin on the newest RELEASED core unless a human kept a tag current per repository, and none did. Ruling (2026-11-20): once a core minor is out, every plugin is at least tested against it; when the fleet's floor moves to it is a separate decision. Report-only at first by the same ruling. `tap/tests/test_plugin_ci_workflow.py` |
| req-tap-plugin-extdev-repo-ci-17 | A Plugin's Migrations Are Replayed On A Trigger | In Development | `plugin-nightly.yml` runs a `from-zero` row against core `main` on the nights a trigger fires, on by default (input `migrations`), with the migration rows' job timeout (`migrations_timeout_minutes`). A `migration-triggers` job decides each night, remembering nothing between nights, with `tap.ci_triggers`: it fires when a migration file changed between the plugin's latest release and its head (a merged migration pull request, until the release that ships it), when the plugin has no release, or when core `main` carries a from-zero trigger (`req-boot-schema-from-models-5`) since core's latest release; a change it cannot measure fires it. The row calls `plugin-ci.yml` with `schema_parity: true`: boot-and-test boots the plugin's profile with `TAP_BOOT_INSTALL__SCHEMA_FROM_MODELS=false`, so every app migrates from zero, then runs `tap.schema_parity` and fails on any difference between a migrated and a model-built database, or on a harness that has no `tap.schema_parity`. On that road the fast set, the test-DB template, the suite and the after-tests command do not run, and the summary is red unless the parity step succeeded. `schema_parity` defaults false, so a pull request never takes the road. The row feeds the migration rows' verdict (`migration-rows`), which fails a skip where the trigger fired; that verdict is the owner issue's second row: when the `main` row passes and the verdict fails, the owner issue is filed or updated as for a red `main` row; and a cancelled verdict, which proved nothing, makes a night whose `main` row passed `cancelled`, so the issue neither opens nor closes (a cancelled replay must not close an issue a failed one opened). | Since tap#1258 every database plugin CI makes is built from the models, and core's own `from-zero` lane (`req-boot-schema-from-models-5`) installs only core and the `core_ci` fixture plugins. tap#1262; approved as the follow-up to tap#1258 (aws-build). Nightly until tap#1420, which made the nightly row the upgrade (-19): since the reset release's D3 every install is model-built, so a plugin's replay from zero proves only what a trigger can change. Not built: the plugin pull request lane itself does not take the road on a migration change (a second boot job there would rename the checks every plugin repository's ruleset requires); the change is replayed on the first night after it merges, and every night until its release. `tap/tests/test_plugin_ci_workflow.py` |
| req-tap-plugin-extdev-repo-ci-18 | A Plugin's Models Need No New Migration | In Development | boot-and-test, on every road (a pull request, the nightly's `main` and release rows, and its migration rows), runs `manage.py makemigrations <labels> --check --dry-run -v 3` in the booted web container after the stack is healthy and before the parity step and the suite. The labels are those of every installed app whose module is `tap_plugin.<slug>` or below it, read from the booted app registry; an empty set fails the step closed without checking. A migration owed fails the step, prints the migration Django would write, and names the remedy: generate it against the core the run used and commit it, give it by hand the dependency on the core migration a `BaseModel` change came from, and raise `requires_tap` to that core in the same pull request. The job summary records the check's outcome and labels and is red unless it succeeded, on the migration roads too. | Ruling George 2026-11-23 (Q57a, Issue# 1284 - tap), for the base-model release (Issue# 1288 - tap): every database plugin CI makes is built from the models (tap#1258), so nothing else red-flags a plugin whose `BaseModel` gained `spine_deleted_at` and `spine_dimensions` and lost the typed `batch_id` with no migration for it; the field's `migrate` and, since `req-grid-entity-spine-copies` rule 20, its boot would be the first to fail. Not caught by it: a regenerated migration that lacks the dependency on `tap_grid` `0001_baseline` (`0023_spine_copies` before the 0.6.0 reset; the autodetector's state is the same either way). A caller reaches the check only when its `plugin-ci.yml` pin moves. Step `Migrations — the plugin's models need no new migration`; `tap/tests/test_plugin_ci_workflow.py` runs the step's own body under a stub `docker`. Run by hand on 2026-11-23 inside a hard-things web container with `docker` stubbed to run in place: red on the grid-fixtures plugin without its regenerated `0004`, printing the would-be migration; green with it. |
| req-tap-plugin-extdev-repo-ci-19 | A Plugin Upgrades From The Supported Release | In Development | `plugin-ci.yml`'s `upgrade` input takes `plugin-head` or `released-plugin` (empty, the default, runs no upgrade; any other value, `upgrade` with `schema_parity`, or `upgrade` with the deprecated `boot_profile` fails in `conformance`). The road first mints a populated database on a pinned product composition: core's supported release (GitHub's latest, `vX.Y.Z` only) on its provenance-verified `tap-web` and `tap-db` images and its own tree, with the plugin at its latest release (`vX.Y.Z` only, its commit read from the forge) and that release's in-package ci record, so its dependency pins, booted model-built on the release's own `docker-compose.yml`; the release's own `tap.schema_parity --mint-fixture` writes and dumps the fixture, and that stack and tree are removed. The harness then boots model-built with the plugin's head (`plugin-head`) or the same release unchanged (`released-plugin`, the plan's D12), and `tap.schema_parity --upgraded --source-dump` must pass; a harness without that road fails closed. Both compositions also install the fixture plugin the upgrade fixture writes (`validation_sample`, `tap_boot.upgrade_fixture.FIXTURE_PLUGIN`), which no plugin's ci record names: a declared step (`.github/actions/ci-fixture-plugin`, on the upgrade road only) adds that tree's own `core_ci` entry for it, `enabled: true` and an in-tree editable source whose nonempty path resolves, symlinks followed, to a directory strictly inside that tree, to the staged profile, and a tree whose `core_ci` does not declare it so, or a profile declaring it from another source or not enabled, fails with the reason rather than skipping it (tap#1730). A plugin with no release fails with the reason. The fast set, template, suite and after-tests command do not run, and the summary is red unless the upgrade step succeeded. `plugin-nightly.yml` runs both every night against core `main` (`upgrade` and `released-plugin` rows, input `migrations`, `migrations_timeout_minutes`), and the migration rows' verdict requires both. | tap#1420; the 0.6.0 compatibility-break plan's step 8 and D12. Booted model-built, the road skips the from-zero replay the nightly `migrations` row paid (about 13 minutes on aws_core). The released plugin runs from its release tag's source tree, which is what its wheel is built from; installing the published wheel itself would need its dependency closure as wheels too. tap#1730: from 2026-11-28 the fixture wrote `validation_sample` data, so every plugin's upgrade rows failed until both compositions installed it. `tap/tests/test_plugin_ci_workflow.py`, `tap/tests/test_ci_shared_actions.py`. Unobserved until a plugin's nightly pins a `plugin-nightly.yml` that carries it. |

### Grid-Plugin Protocol Version
----
RID: `req-tap-plugin-extdev-protocol`

Status: `Proposed`

**Deferred — pinned to the GitHub-org refactor under CI/CD hardening.**

A coarse, slow-moving integer that versions *only* the core↔plugin wire contract
(the service-layer surface, boot hooks, registry shapes, edge-type APIs a plugin
calls) — decoupled from core's product version. Core advertises the protocols it
accepts (`accepts_protocol = [N-1, N]`); a plugin declares the protocol it needs
(`provides_protocol = N`); they negotiate at boot on the integer, not the product
version. This is Terraform's plugin-protocol model: product versions move
constantly, the protocol changes rarely, so a plugin spans many core releases
untouched, and a core that accepts a *range* lets one plugin straddle a migration
(Terraform's mux).

#### Rationale for deferral

`requires_tap` (build now) already gives a fail-closed floor. The protocol version
is the durable upgrade, but its cost is *defining the contract surface* — enumerating
what the core↔plugin contract actually is — which is most cheaply done as part of
the org refactor / CI/CD hardening wave rather than speculatively now. This is a
named deferral, not an omission: the org refactor is the trigger to build it.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-extdev-protocol-1 | Protocol Field | Proposed (Deferred) | Plugins declare `provides_protocol`; core declares `accepts_protocol` (a range). | Home: manifest + a core constant. |
| req-tap-plugin-extdev-protocol-2 | Boot Negotiation | Proposed (Deferred) | Boot refuses a plugin whose `provides_protocol` is outside core's `accepts_protocol`. | Sibling to the compat gate. |
| req-tap-plugin-extdev-protocol-3 | Decoupled Cadence | Proposed (Deferred) | The protocol integer bumps only on breaking contract changes, independent of product semver. | The whole point. |

### Signed Release Artifacts
----
RID: `req-tap-plugin-extdev-signing`

Status: `Proposed`

**Deferred — pinned to the GitHub-org refactor under CI/CD hardening. Signing
identity is org-rooted; building it before the org exists means rebuilding it.**

Release tags (or the boot-record digests that pin them) are signed with a publisher
key and verified at install/boot; a mismatch refuses the plugin. This closes the
moved-tag / compromised-repo gap that a bare git tag (mutable, forgeable) leaves
open. Prior art: Terraform (GPG at `init`), Grafana (PGP, refuses unsigned in prod),
VS Code (registry-signed). Extends the existing integrity-verified boot-record path
to publisher signatures.

#### Rationale for deferral

For the Aug-1 friendly-developer phase the trust boundary is already tight — TAP
controls the org, the repos, and the read-only PAT, and the developers are known.
Signing earns its keep when the publisher set widens or for the customer/appliance
delivery. Per the security posture (cheap-now / expensive-later), the *seam* is
worth laying early — but its identity root is the org, so it rides the org refactor.
Cross-references `req-cicd-supply-chain-provenance` (Sigstore/cosign + SBOM), which
is the same signing capability at the artifact layer.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-extdev-signing-1 | Signed Tags/Digests | Proposed (Deferred) | Release tags or boot-record digests are signed by a publisher key. | Org-rooted identity. |
| req-tap-plugin-extdev-signing-2 | Verified At Install | Proposed (Deferred) | Boot verifies the signature and refuses on mismatch. | Extends integrity-verified boot-record. |
| req-tap-plugin-extdev-signing-3 | Standard Provenance | Proposed (Deferred) | Aligns with `req-cicd-supply-chain-provenance` (Sigstore/cosign, SBOM). | One signing story, two layers. |

## Non-Goals (this contract, now)

- A plugin **registry / marketplace** (discovery, ratings, central index). The
  roadmap ranks marketplace ecosystems as Lower; git-repo-per-plugin + boot-record
  pins is the v0 distribution model. A curated git-index-of-manifests (krew/Datadog
  model) for discovery/trust is a candidate later, not now.
- **Graceful "fall-forward"** degradation (Shopify's serve-oldest-supported). v0 is
  hard-refuse on compat mismatch; a degrade mode is a later decision.
- A plugin **scaffolding generator** command. The plugin-creation skill fills this
  role today; a first-class `tap new-plugin` generator is deferred.
