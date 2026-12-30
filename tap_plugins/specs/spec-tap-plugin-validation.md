# Plugin Validation Specification

## Philosophy

Plugin validation is an author-facing TAP capability for confirming that a plugin is structurally sound before the author tries to use it in a live TAP installation. The validator should exercise the same TAP codepaths used by the application wherever possible so that plugin authors do not have to guess whether a passing validation result actually corresponds to real TAP behavior.

In v0, plugin validation is intentionally narrow. It validates one plugin at a time, starting from an explicit plugin root directory, and focuses on structural correctness. This keeps the first version useful for day-to-day plugin authoring without prematurely coupling the validator to full Django startup or runtime execution.

The validator is a TAP feature, not a third-party lint layer. It should live inside `tap_plugins`, share TAP's own manifest and validation code, provide stable machine-readable output, and also be convenient to use from the command line during development and in CI.

## Goals

|    |              |                                                                 |
| :---: | ---       | ---                                                             |
| 1. | Shared Codepaths | Validation reuses TAP's real plugin validation logic wherever possible |
| 2. | Author-Friendly | A plugin author can validate one plugin root directly from the CLI |
| 3. | Machine-Readable | Validation results can be consumed in CI via stable JSON output |
| 4. | Evolvable | The capability starts with structural validation and leaves room for deeper future levels |

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-plugin-validate-scope | [Validation Scope](#validation-scope) | Implemented | One plugin root at a time; three validation levels |
| req-tap-plugin-validate-home | [Validation Package Home](#validation-package-home) | Implemented | Capability lives in `tap_plugins/validate/` |
| req-tap-plugin-validate-codepaths | [Shared TAP Codepaths](#shared-tap-codepaths) | Implemented | Reuse TAP manifest and plugin validation logic |
| req-tap-plugin-validate-levels | [Validation Levels](#validation-levels) | Implemented | Three cumulative levels: structure, loads, runs |
| req-tap-plugin-validate-loads | [Loads Level](#loads-level) | Implemented | Class-path validation via Django import system |
| req-tap-plugin-validate-runs | [Runs Level](#runs-level) | Implemented | Service-layer smoke tests with rollback transaction |
| req-tap-plugin-validate-identity | [Identity Coherence](#identity-coherence) | Implemented | Structure check: package-mode identity chain agrees on disk |
| req-tap-plugin-validate-deps | [Declared Dependencies](#declared-dependencies) | Implemented | Structure check: cross-plugin imports are declared in depends_on |
| req-tap-plugin-validate-scan-manifest | [Scan Manifest Matches](#scan-manifest-matches) | Partially Implemented | Structure check: the committed scan manifest equals a fresh scan; differing fails; missing is reported, and becomes a warning (a `--strict` failure) once the fleet ships manifests |
| req-tap-plugin-validate-compat | [Compatibility Floor](#compatibility-floor) | Implemented | Structure check: `requires_tap` is declared and satisfied by the harness core |
| req-tap-plugin-validate-version | [Version Form](#version-form) | Implemented | Structure check: `plugin_version` is a bare release number, never the `v`-prefixed tag |
| req-tap-plugin-validate-repo | [Repository Scope](#repository-scope) | In Development | Opt-in structure checks on the repository SHELL: CODEOWNERS, the CI lanes, the reusable-caller pin and grant, the nightly lane's shape, the release lane, the waiver ledger |
| req-tap-plugin-validate-pins | [Exact Third-Party Pins](#exact-third-party-pins) | In Development | Repository-scope check: every third-party `[project].dependencies` entry is an exact pin; plugin distributions keep ranges when the repository's CI record installs them from the org, and so does a library tap's own lock pins, provided the range admits the locked version; warns until the fleet measures clean, then refuses |
| req-tap-plugin-validate-cli | [Standalone CLI](#standalone-cli) | Implemented | Module-based CLI for structure level; loads/runs via management command |
| req-tap-plugin-validate-mgmt | [Management Command](#management-command) | Implemented | Django management command supporting all levels |
| req-tap-plugin-validate-output | [Validation Output](#validation-output) | Implemented | Human output and structured JSON output |
| req-tap-plugin-validate-schema | [JSON Schema Contract](#json-schema-contract) | Implemented | Result JSON is validated against a schema |
| req-tap-plugin-validate-strict | [Strict Mode](#strict-mode) | Implemented | Warnings may be promoted to failure |
| req-tap-plugin-edge-naming | [Edge Naming Conformance](#edge-naming-conformance) | Implemented | Structure check: edge slugs name a mechanical action on a destination noun |
| req-tap-plugin-validate-help | [Help Output](#help-output) | Implemented | `-h` and `--help` provide a man-page-style help screen |
| req-tap-plugin-validate-exit | [Exit Codes](#exit-codes) | Implemented | Stable process exit behavior |
| req-tap-plugin-validate-future | [Future Work](#future-work) | Proposed | Directory-of-plugins mode, richer output, and unifying validate/pre-boot enforcement deferred |

### Validation Scope
----
RID: `req-tap-plugin-validate-scope`

Status: `Implemented`

Plugin validation validates exactly one plugin root directory at a time.

#### Implementation

In v0, the validator accepts one required filesystem path that must point to the plugin root. The validator does not auto-discover plugin roots from parent directories and does not validate multiple plugins in one invocation.

The implemented validation scope for v0 is structural validation only. This includes:

- manifest parsing
- manifest structural validation
- path and convention checks
- package-mode identity coherence (slug / namespace / distribution / entry-point agree) — req-tap-plugin-validate-identity
- declared-dependency coverage (every cross-plugin import is declared in `depends_on`) — req-tap-plugin-validate-deps
- compatibility-floor coverage (`requires_tap` is declared and satisfied by the harness core) — req-tap-plugin-validate-compat
- declared class-path validation where supported by existing TAP manifest validation logic
- warnings for undeclared convention files where TAP already emits them

The validator should use TAP's real validation functions rather than duplicating their logic.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-validate-scope-1 | One Plugin Input | Implemented | The validator accepts exactly one plugin root path per invocation. | |
| req-tap-plugin-validate-scope-2 | Plugin Root Required | Implemented | The input path must point at the plugin root itself. | |
| req-tap-plugin-validate-scope-3 | Structure Level Implemented | Implemented | v0 implements structural validation only. | |

### Validation Package Home
----
RID: `req-tap-plugin-validate-home`

Status: `Implemented`

The validation capability lives in its own package subtree under `tap_plugins/validate/`.

#### Implementation

`tap_plugins/validate/` is the primary home for:

- the shared validation service
- output schema files
- CLI support code
- any package-local helpers required by the validator

The specification document remains under `tap_plugins/specs/`, but runtime validation assets should live with the validation implementation.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-validate-home-1 | Package Locality | Implemented | Runtime validation code lives under `tap_plugins/validate/`. | |
| req-tap-plugin-validate-home-2 | Schema Locality | Implemented | The JSON Schema for validator output lives under `tap_plugins/validate/`. | |

### Shared TAP Codepaths
----
RID: `req-tap-plugin-validate-codepaths`

Status: `Implemented`

The validator reuses TAP's own plugin validation codepaths wherever possible.

#### Implementation

The validator should call the same manifest and structural validation functions used by TAP plugin loading, rather than re-implementing manifest parsing, path checking, or class validation in a separate subsystem.

This is allowed to import TAP modules directly. Independence from Django in v0 means the validator should not require Django app startup for the implemented `structure` level, not that it must avoid TAP imports.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-validate-codepaths-1 | TAP Imports Allowed | Implemented | The validator may import TAP modules directly. | |
| req-tap-plugin-validate-codepaths-2 | Shared Manifest Logic | Implemented | Manifest parsing and validation reuse TAP's real implementation codepaths. | |
| req-tap-plugin-validate-codepaths-3 | No Parallel Validation Logic | Implemented | The validator does not maintain a divergent second copy of manifest validation logic. | |
| req-tap-plugin-validate-codepaths-5 | Falsifier Classes And Coverage | Implemented | The loads level imports each `[falsifiers]` row and fails one that is not a `tap_grid.falsifiers.Falsifier` subclass (`falsifier-classes`), and warns per model that is a declared containment target with no `[falsifiers]` row (`falsifier-coverage`; `--strict` promotes). Same registry the loader fills; no second copy of the rule. | `_check_falsifier_classes`, `_check_falsifier_coverage`; `tap_plugins/tests/test_manifest_falsifiers.py::TestValidateChecks`. Issue# 644 - tap. |
| req-tap-plugin-validate-codepaths-4 | Edge Declarations Resolve | Implemented | The structure level reads each model's `OUTBOUND_EDGES` / `INBOUND_EDGES` / `CONTAINMENT_EDGES` and each `HOTLINKS` entry's `edge_type` statically and fails on an edge type that neither the plugin's manifest, core, nor a declared dependency defines; an edge of an undeclared plugin fails as an undeclared dependency; a declared-but-uninstalled dependency's edge is informational; a non-literal declaration warns. Same predicate as the boot-time check `tap_grid.E004` (`tap.edge_declarations`). | `_check_edge_declarations`; `tap_plugins/tests/test_validate_edge_declarations.py`. Issue# 583 - tap; `HOTLINKS` added by Issue# 910 - tap (`req-grid-hotlink-model-5`). |

### Validation Levels
----
RID: `req-tap-plugin-validate-levels`

Status: `Implemented`

Plugin validation defines named levels that progressively exercise more of the plugin's TAP contract.

#### Implementation

The validator defines these level names:

- `structure` — manifest parsing, path checks, edge file validation, package-mode identity coherence (req-tap-plugin-validate-identity), and declared-dependency coverage (req-tap-plugin-validate-deps). No Django required.
- `loads` — all structure checks plus class-path validation via Django's import system. Requires Django app startup.
- `runs` — all loads checks plus service-layer smoke tests (create_node, create_edge, grift_import). Requires Django app startup and a database. Runs inside an atomic transaction that rolls back so no data is persisted.

Each level is a superset of the previous level: `runs` includes everything from `loads`, which includes everything from `structure`.

The default level is `structure`.

`structure` is available from the standalone CLI. `loads` and `runs` require Django and are only available via the management command. The standalone CLI rejects `loads` and `runs` with a message directing the user to the management command.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-validate-levels-1 | Three Level Names | Implemented | The validator defines `structure`, `loads`, and `runs`. | |
| req-tap-plugin-validate-levels-2 | Default Structure Level | Implemented | The default level is `structure`. | |
| req-tap-plugin-validate-levels-3 | Levels Are Cumulative | Implemented | Each level includes all checks from the previous level. | |
| req-tap-plugin-validate-levels-4 | CLI Structure Only | Implemented | The standalone CLI supports `structure` only; `loads` and `runs` direct users to the management command. | |
| req-tap-plugin-validate-levels-5 | Loads Requires Django | Implemented | `loads` requires Django app startup for class-path validation. | |
| req-tap-plugin-validate-levels-6 | Runs Requires Database | Implemented | `runs` requires a database and exercises the service-layer write pipeline. | |
| req-tap-plugin-validate-levels-7 | Runs Rollback Transaction | Implemented | `runs`-level checks execute inside an atomic transaction that rolls back, leaving no persisted data. | |

### Loads Level
----
RID: `req-tap-plugin-validate-loads`

Status: `Implemented`

The `loads` level validates that manifest-declared classes can be imported and pass TAP contract checks.

#### Implementation

`loads` runs all `structure` checks, then additionally:

- imports each declared model class path and verifies `ENTITY_TYPE` matches the manifest slug
- imports each declared editor class path and verifies it is a concrete `EditorDescriptor` with matching entity type
- imports each declared search callable path and verifies it is callable
- for each model with a non-empty `ENTITY_ICON`, validates the icon key is kebab-case and the corresponding SVG file exists in the plugin's static icons directory per `spec-grid-icon.md`

These checks reuse `validate_manifest_classes()` from `tap_plugins/manifest.py` and `validate_icon_key()` from `tap_grid/icon.py`, which are the same codepaths used at startup and render time.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-validate-loads-1 | Model Class Validation | Implemented | Each declared model class imports and has matching ENTITY_TYPE. | |
| req-tap-plugin-validate-loads-2 | Editor Class Validation | Implemented | Each declared editor class imports, instantiates, and matches entity type. | |
| req-tap-plugin-validate-loads-3 | Search Callable Validation | Implemented | Each declared search callable imports and is callable. | |
| req-tap-plugin-validate-loads-4 | Shared Codepath | Implemented | Loads-level class validation reuses TAP's real manifest validation functions. | |
| req-tap-plugin-validate-loads-5 | Icon Validation | Implemented | Models with ENTITY_ICON must have a valid kebab-case key and a corresponding SVG file in the plugin's static icons directory. | |

### Runs Level
----
RID: `req-tap-plugin-validate-runs`

Status: `Implemented`

The `runs` level validates that the plugin's TAP surfaces work through the service-layer write pipeline.

#### Implementation

`runs` runs all `loads` checks, then additionally:

- attempts `create_node` for each declared model type using an auto-generated minimal payload
- attempts `create_edge` for each declared edge type that has explicit sources and targets
- attempts `grift_import` for each declared GRIFT bundle

All `runs`-level checks execute inside an atomic database transaction that rolls back at the end. This exercises the full write pipeline (validation, entity creation, FLIP stamping, history recording) without persisting any data.

**Auto-payload generation:** For each model type, the validator builds a minimal payload from `CREATE_REQUIRED` and `FIELD_CRUD_SCHEMA`. It generates synthetic values by JSON Schema type:

- `"string"` → `"test"` (or `"t" * minLength` if minLength is specified)
- `"string"` with `"format": "uuid"` → a generated UUID, as text (a `RunMinted` type's required `tap_run_id` is one, `req-tap-cares-run-id`); any other `format` is not read
- `"integer"` → `1`
- `"boolean"` → `false`
- `"object"` → `{}`
- `"array"` → `[]`
- nullable types (e.g. `["string", "null"]`) → the non-null synthetic value

If `create_node` fails with the auto-generated payload, that is a real validation failure indicating misconfigured schemas or required fields.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-validate-runs-1 | Create Node Smoke Test | Implemented | `create_node` succeeds for each declared model type with an auto-generated payload. | |
| req-tap-plugin-validate-runs-2 | Create Edge Smoke Test | Implemented | `create_edge` succeeds for edge types with explicit source and target constraints. | |
| req-tap-plugin-validate-runs-3 | GRIFT Import Smoke Test | Implemented | `grift_import` succeeds for each declared GRIFT bundle. | |
| req-tap-plugin-validate-runs-4 | Transaction Rollback | Implemented | All runs-level checks execute inside an atomic transaction that rolls back. | |
| req-tap-plugin-validate-runs-5 | Auto Payload Generation | Implemented | Payloads are auto-generated from FIELD_CRUD_SCHEMA and CREATE_REQUIRED without plugin-authored fixtures. | |

### Identity Coherence
----
RID: `req-tap-plugin-validate-identity`

Status: `Implemented`

A structure-level check verifies that a package-mode plugin's identity chain agrees end to end on the source tree.

#### Implementation

`req-tap-plugin-arch-identity` requires a single identity to run unbroken across four surfaces: the manifest `slug`, the namespace package segment (`tap_plugin/<slug>/`), the distribution name (`<slug>-tap`; the legacy `tap-plugin-<slug>` is accepted with a deprecation notice), and the `tap.plugins` entry-point key. The pre-boot conformance gate (`conformance_gate` in `tap/preboot.py`) enforces this from *installed* distribution metadata. This check enforces the same chain from the *on-disk source tree*, so a drift is caught at author time — before the plugin is ever built or installed.

The `identity-coherence` check (structure level, no Django) verifies, for a package-mode plugin:

- the namespace package directory is `<plugin_root>/tap_plugin/<slug>/` (segment equals the manifest slug);
- `pyproject.toml` exists at the plugin root and its `[project].name` is one of `dist_names_for_slug(slug)` — `<slug-with-dashes>-tap` passes, the legacy `tap-plugin-<slug-with-dashes>` passes with a DEPRECATED info notice (not a warning: `--strict` promotes warnings, and every plugin repo's CI runs strict), anything else fails;
- the `[project.entry-points."tap.plugins"]` table declares exactly one key, equal to the slug, whose target is under the `tap_plugin.<slug>` namespace.

The check reuses `dist_names_for_slug`, `NAMESPACE_PACKAGE`, and `TAP_PLUGINS_ENTRY_POINT_GROUP` from `tap/preboot.py` rather than re-deriving the conventions. Legacy flat plugins (manifest at the plugin root, no `tap_plugin/` namespace and no `pyproject.toml`) predate the identity chain and are reported as *not applicable* (pass) rather than failed.

This check and the pre-boot `conformance_gate` currently enforce the identity chain in parallel (source tree vs installed metadata). Unifying them onto one implementation is a named, deliberate deferral — see req-tap-plugin-validate-future.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-validate-identity-1 | Namespace Segment | Implemented | The `tap_plugin/<segment>/` directory name equals the manifest slug. | |
| req-tap-plugin-validate-identity-2 | Distribution Name | Implemented | `pyproject.toml` `[project].name` is `dist_name_for_slug(slug)` (`<slug>-tap`); the legacy `tap-plugin-<slug>` form passes with a DEPRECATED info notice — never a warning, since `--strict` would fail it fleet-wide (req-tap-plugin-arch-identity-2 transition). | amended 2026-08-26 |
| req-tap-plugin-validate-identity-3 | Entry-Point Key | Implemented | The `tap.plugins` entry-point group declares exactly one key equal to the slug, targeting the `tap_plugin.<slug>` namespace. | |
| req-tap-plugin-validate-identity-4 | Legacy Flat Inapplicable | Implemented | Flat legacy layouts (no namespace/pyproject) report the check as not applicable rather than failing. | |
| req-tap-plugin-validate-identity-5 | Reuses Pre-Boot Conventions | Implemented | The check imports the naming conventions from `tap/preboot.py` rather than re-deriving them. | |

### Declared Dependencies
----
RID: `req-tap-plugin-validate-deps`

Status: `Implemented`

A structure-level check verifies that every cross-plugin import is declared in the manifest's `depends_on`.

#### Implementation

`req-tap-plugin-arch-dependencies` requires each plugin's manifest `depends_on` to cover every *other* plugin it imports, so the boot install order can satisfy them. The pre-boot dependency-consistency guard (`dependency_consistency_guard` in `tap/preboot.py`) enforces `declared ⊇ observed` across a whole profile. This check applies the same rule to a single plugin at author time.

The `declared-dependencies` check (structure level, no Django) computes:

- `observed` — the set of *other* plugin slugs imported via `tap_plugin.<other>`, from a static AST scan of the plugin's package directory (`tap.plugin_deps.scan_observed_imports`);
- `declared` — the slugs in the manifest's `depends_on` (`tap.plugin_deps.read_declared_depends_on`).

The check fails for each slug in `observed - declared` (an undeclared import). Declared-but-unimported edges (pure data/vocabulary dependencies — e.g. one plugin seeding another plugin's node types by string reference, never importing it) are legitimate and reported as informational, not flagged. The check reuses `tap.plugin_deps` — the same scanner the pre-boot guard uses.

This check, the per-commit `PluginDependencyConsistencyGuard` (`tap_plugins/guards/dependency_consistency.py`, whole-repo declared ⊇ observed), and the pre-boot `dependency_consistency_guard` now enforce declared-dependency coverage on three surfaces in parallel (single plugin at author time / whole repo per commit / whole profile at boot). All three share the `tap.plugin_deps` scanner, so they agree by construction; unifying them onto one implementation is a named, deliberate deferral — see req-tap-plugin-validate-future.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-validate-deps-1 | Undeclared Import Fails | Implemented | Each `tap_plugin.<other>` import with no matching `depends_on` slug fails the check. | |
| req-tap-plugin-validate-deps-2 | Declared Import Passes | Implemented | An imported plugin declared in `depends_on` passes. | |
| req-tap-plugin-validate-deps-3 | Data Dependency Allowed | Implemented | A declared-but-unimported dependency (data/vocabulary) is informational, not a failure. | |
| req-tap-plugin-validate-deps-4 | Reuses Scanner | Implemented | The check reuses `tap.plugin_deps` rather than re-implementing import scanning. | |

### Scan Manifest Matches
----
RID: `req-tap-plugin-validate-scan-manifest`

Status: `Partially Implemented`

A structure-level check holds the plugin's committed scan manifest (`req-tap-plugin-arch-scan-manifest`) equal to a fresh scan of its source. It is the CI half of the manifest's trust: the plugin report reads the file instead of scanning only because this check refused every release whose file was wrong.

#### Implementation

The `scan-manifest` check (structure level, no Django) builds the manifest the package should carry — `slug` and `plugin_version` from `tap-plugin.toml`, `observed_imports` from `tap.plugin_deps.scan_observed_imports` — and compares each field with the committed `tap_plugin/<slug>/<slug>.scan-manifest.json`. It shares one implementation (`tap_plugins.scan_manifest.check`) with `manage.py plugin_scan_manifest --check`. Plugin CI's conformance job runs `validate_plugin --strict`, so the check needs no new step in the reusable workflow.

A missing manifest is reported, not warned, until the fleet ships one: `--strict` turns every warning into a failure, and each plugin's nightly row runs against core `main`, so a warning would turn every plugin red the night this lands, before its rollout. The gap stays visible meanwhile — the plugin report labels the plugin `manifest_missing` on every instance — and raising it to a warning (-4) is part of the rollout.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-validate-scan-manifest-1 | Missing Is Reported | Implemented | A plugin without a scan manifest gets an informational message naming the writer command; the check does not fail. | Transitional; -4 replaces it |
| req-tap-plugin-validate-scan-manifest-2 | Difference Fails | Implemented | Anything at the manifest path that is not a regular file (a directory, a dangling symlink), a manifest that does not read against its schema, or whose `schema_version`, `slug`, `plugin_version` or `observed_imports` differs from a fresh scan, fails the check with each difference named. | |
| req-tap-plugin-validate-scan-manifest-3 | Match Passes | Implemented | A manifest equal to a fresh scan passes. | |
| req-tap-plugin-validate-scan-manifest-4 | Missing Warns | Proposed | Once every plugin ships a scan manifest, a missing one is a warning, which `--strict` (plugin CI) turns into a failure. | Raised with `req-tap-plugin-arch-scan-manifest-6` |

### Edge Naming Conformance
----
RID: `req-tap-plugin-edge-naming`

Status: `Implemented`

A structure-level check that every declared edge slug follows the `<ACTION>_<OBJECT>`
convention (`tap_grid/skills/add-edge/SKILL.md`): a plain mechanical verb plus the
destination noun it acts on — `ASSUMES_ROLE`, `TRUSTS_ISSUER`, `WRITES_LOGS`.

**Why here rather than in core's guard harness.** Core's guards walk `REPO_ROOT`, and
evicted plugins live in their own repositories, so a core-tree guard would scan zero edges
and pass — the cross-repo blind spot recorded in `tap#216`. `validate_plugin` already runs
on every plugin repo's own CI through the reusable conformance job, which makes it the only
surface that reaches plugin code wherever it lives.

**What is checked, and what deliberately is not.** Three structural rules, measured against
all 34 edges then declared across `github_core`, `aws_core` and `identity_core`, with no
false positives:

| Rule | Fails when | Violations found |
| --- | --- | ---: |
| `bare-verb` | the slug has fewer than two tokens | 2 |
| `modal-prefix` | it begins with a modal or auxiliary (`CAN_`, `HAS_`, `IS_`, `WILL_`, …) | 5 |
| `trailing-preposition` | it ends in a preposition, naming a direction but no object | 9 |

`_FROM` is exempt from the third rule **only when an object noun precedes it** — it is the
reserved data-reversal marker (`RETRIEVES_CERT_FROM`), so treating it as an ordinary
preposition would fail the two edges the convention holds up as exemplary. A bare
`VERB_FROM` still fails, or the marker becomes a way to opt out by suffix.

A fourth rule was built, measured and **rejected**: "the object noun should match the
destination type" flagged 18 of 34 edges, a ~53% false-positive rate. Abbreviation
(`OWNS_REPO` -> `github_repository`) and semantic-rather-than-lexical objects
(`EXEMPTS_ACTOR` -> `github_account`) are both correct and both trip it. It is recorded here
because it would have shipped as permanently baselined noise, and a check nobody can clear
is a check everybody scrolls past.

**The one official exception: compound-edge role names.** A compound edge's middle node carries
the action, so its role edges name roles rather than actions: `<KIND>_SOURCE`,
`<KIND>_DESTINATION` and `<KIND>_CARRIER`, after computing_core's `APPLICATION_FLOW_SOURCE` /
`APPLICATION_FLOW_DESTINATION`, with the source always the initiator; the path role is
`TRAVERSES_COMPONENT` (`req-grid-edge-compound-4`). The exception is from the convention's
meaning, not from these structural rules, which the role names already pass. It is closed by
the declaration rather than by this check: `COMPOUND_EDGE`'s parser refuses a role edge named any
other way, and an edge that is not a declared compound edge's role edge gets no exception.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-edge-naming-1 | Structural Rules Only | Implemented | The check applies three mechanical rules to the slug alone. No rule requires judgement about meaning, so a failure is never arguable. | Measured at zero false positives across 34 real edges. |
| req-tap-plugin-edge-naming-2 | Reserved Suffix Honoured | Implemented | `_FROM` exempts a slug from the trailing-preposition rule only when an object noun precedes it; `VERB_FROM` alone still fails. | Otherwise the data-reversal marker becomes an opt-out. |
| req-tap-plugin-edge-naming-3 | Debt Is Baselined, Never Waived | Implemented | Known violations live in `<plugin>/guards/baselines/edge_naming.txt` as `SLUG::rule` and report as INFO. Anything unbaselined fails. | Per-plugin, matching the domain-article baseline, so a plugin carries its own debt and takes it away on eviction. |
| req-tap-plugin-edge-naming-4 | The Baseline Only Shrinks | Implemented | An entry that no longer violates fails the check. | An exemption that exempts nothing misstates how strict the check above it is. |
| req-tap-plugin-edge-naming-5 | Compound-Edge Role Names Pass | Implemented | `<KIND>_SOURCE`, `<KIND>_DESTINATION`, `<KIND>_CARRIER` and `TRAVERSES_COMPONENT` pass the structural rules unbaselined; the role-name exception to `<ACTION>_<OBJECT>` is enforced by the `COMPOUND_EDGE` parser (`req-grid-edge-compound-4`), not by a waiver here. | `tap_grid/tests/test_compound_edge.py::TestDeclaration::test_role_names_pass_the_structural_naming_check` |

### Compatibility Floor
----
RID: `req-tap-plugin-validate-compat`

Status: `Implemented`

A structure-level check verifies the plugin's `requires_tap` compatibility floor
against the core running in the developer's harness.

#### Implementation

`req-tap-plugin-extdev-compat-floor` (the VS Code `engines.vscode` model) has a plugin
declare `requires_tap` — a PEP 440 range of core (`tap`) versions it supports — and
the pre-boot compatibility gate (`_requires_tap_gate` in `tap/preboot.py`) refuse a
mismatch at standup. This check surfaces the same thing at author time, in the
developer's own cloned-core harness, before release.

The `requires-tap` check (structure level, no Django) resolves the harness core
version via `tap.core_version.core_tap_version()` (installed metadata, falling back
to `<repo>/pyproject.toml`) and:

- **absent** `requires_tap`, a range with no single lower bound, or a lower bound below
  TAP's compatibility floor (`COMPAT_FLOOR`) → fails, with or without `--strict`, naming the
  floor and what to declare. It is the rule the pre-boot gate, plugin CI and the plugin release
  lane apply (`req-tap-plugin-extdev-compat-floor-4`), asked of the one function they all ask,
  `tap.compat_floor.requires_tap_problem`, so nothing is inferred from an absent floor here
  either (ruled 2026-11-28, Q90b; until then an absent floor was an informational note);
- **declared and satisfied** by the harness core → passes (informational);
- **declared but not satisfied** by the harness core → fails — the plugin would be
  refused at boot against this core.

The specifier is validated at manifest parse (`req-tap-plugin-manifest-v0-top-6`), so a
malformed value fails the upstream `manifest-parse` check; here the value is either
absent or well-formed. The check reuses `tap.compat_floor` and `tap.core_version` — the
same helpers the pre-boot gate uses — so author-time and boot-time agree by construction.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-validate-compat-1 | Absent Or Below The Floor Fails | Implemented | A plugin with no `requires_tap`, with a range that has no single lower bound, or with a lower bound below `COMPAT_FLOOR` fails the check, with or without `--strict`, and the failure names `COMPAT_FLOOR` and what to declare. | Same rule as boot, plugin CI and release (`tap.compat_floor.requires_tap_problem`, `req-tap-plugin-extdev-compat-floor-4`); was "Absent Informational" until Q90b (2026-11-28). |
| req-tap-plugin-validate-compat-2 | Satisfied Passes | Implemented | A `requires_tap` satisfied by the harness core passes. | |
| req-tap-plugin-validate-compat-3 | Unsatisfied Fails | Implemented | A `requires_tap` the harness core does not satisfy fails the check. | Mirrors the pre-boot refusal. |
| req-tap-plugin-validate-compat-4 | Shared Resolver | Implemented | The check reuses `tap.compat_floor` and `tap.core_version` rather than re-deriving version logic. | Agrees with the boot gate. |

### Version Form
----
RID: `req-tap-plugin-validate-version`

Status: `Implemented`

A structure-level check verifies that `plugin_version` is the bare release number.

#### Implementation

Only the git tag carries the `v` (`v0.1.0`); every version field in a manifest is the bare number (`0.1.0`)
(`req-tap-plugin-manifest-v0-top-7`). The `plugin-version-form` check (structure level, no Django) matches the
value against `tap.plugin_release.BARE_VERSION_RE`, the same pattern the release tool derives its tag from, so
what a release writes and what the validator accepts cannot drift. It is a plain regex, not
`packaging.version.Version`, which accepts a leading `v`.

The check is author time and fails at every level, not only `--strict`. It is not a manifest-parse rule: a tag
published with a `v` in its manifest keeps loading, so a boot record pinned to it does not stop booting.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-validate-version-1 | Bare Passes | Implemented | A `plugin_version` of `MAJOR.MINOR.PATCH`, with or without a `-pre`/`+build` suffix, passes. | |
| req-tap-plugin-validate-version-2 | Tag Form Fails With A Hint | Implemented | `plugin_version = "v0.1.0"` fails, and the message names the bare form to write. | Fails without `--strict`. |
| req-tap-plugin-validate-version-3 | Malformed Fails | Implemented | A value that is not a release number (`dev`, `0.1`, `1.2.3.4`) fails. | |
| req-tap-plugin-validate-version-4 | One Pattern | Implemented | The check uses `tap.plugin_release.BARE_VERSION_RE`, the pattern the release tool derives its tag from. | |

### Repository Scope
----
RID: `req-tap-plugin-validate-repo`

Status: `In Development`

An opt-in check set over the plugin **repository** — the shell around the package: the CI
lanes, the pin on core's reusable workflow, and the file that names a human owner.

#### Implementation

Every other check in this specification reads the *package*: the manifest, the declared
surfaces, the layout, the boot record. The plugin standard also asks things of the
*repository* that nothing checked at all, and their absence was found three separate ways —
four live generations of the CI caller across the fleet, no `CODEOWNERS` in any sampled
repository, and twelve hand-added `ci.boot.json` files. One cause: the repository shell is
transcribed by hand from a prose skill on creation day, and nothing re-applies the standard
afterwards.

The checks live in `tap_plugins/validate/repo.py` and follow the same shape as every other
check — a `CheckResult` with `Message`s carrying a `path` — so the JSON envelope
(`req-tap-plugin-validate-schema`) is unchanged and a repair hook has the path it needs.

**What is asked, and at what severity:**

- **`repo-codeowners`** — a `CODEOWNERS` at one of the three paths GitHub recognises
  (`CODEOWNERS`, `.github/CODEOWNERS`, `docs/CODEOWNERS`). Absent → **warning**: commandment
  C4 of the plugin standard ("every plugin names a human owner") is currently and
  deliberately unmet: `CODEOWNERS` is optional under the current policy, to be set once a
  plugin is sensitive enough to warrant the forced-review step it brings. **Precedence is
  modelled, because the two directions of the same mistake need opposite verdicts.** GitHub
  consults the first of `.github/CODEOWNERS`, `CODEOWNERS`, `docs/CODEOWNERS` and ignores the
  rest, so: the EFFECTIVE file declaring no owner rule → **failure**, and rules in a
  lower-precedence file do not rescue it, because that file is ignored; a ruleless file at an
  ignored path while the effective one has rules → **warning**, since ownership is enforced but a
  ruleless CODEOWNERS left in the tree reads as ownership to every human who opens it.
  An owner must be RESOLVABLE, not merely present: `* @` is a syntactic rule naming nobody, and a
  check whose point is that presence is not correctness cannot itself count a present non-owner.
  `@user`, `@org/team` and a bare email resolve; `@`, `@org/` and `@a/b/c` do not.
- **`repo-workflows`** — `.github/workflows/ci.yml` must exist (**failure** if absent: it is
  the admission gate, and a repository with no lane is green by having no lane);
  `.github/workflows/nightly.yml` must too (**failure** if absent — the ratchet fired once
  the fleet carried one, which it does at 24 of 24). The per-repo lane is the only thing that
  BOOTS a plugin against core `main`, and now the only thing that probes it at all: core's
  central sweep (`nightly-plugins.yml`) discovered every plugin repository and ran the
  conformance gate across it — `validate_plugin --strict`, no boot and no plugin test suite —
  and that sweep is retired. So a repository without the lane is not partially covered; it is
  covered by nothing. An earlier draft of this message leaned on the sweep as reassurance, and
  `repo.py` records that correction, because a check that misstates its finding sends someone to
  fix the wrong thing and makes the checker's other claims less believable. What remains genuinely unruled is not whether the lane should exist
  but who receives its red when the plugin author cannot fix it (`tap#367`) — which a
  nightly-SHAPE check (does the lane call `plugin-ci.yml` with `harness_ref: main`, and does it
  route a failure to an issue in the plugin's own repo?) would settle, and which this
  requirement does not yet ask for.
- **`repo-ci-caller-pin`** — every `uses:` naming a workflow core publishes under
  `unified-systems-com/tap/.github/workflows/` must pin a 40-character commit SHA
  (**failure** on a tag, a branch, or no ref at all: a name is re-pointable by whoever
  controls it, so core's code that runs here is not the code this repository reviewed —
  plugin standard C7, `req-tap-plugin-extdev-repo-ci-9`, and `tap#376`'s done-test, which
  asks that no plugin repository reference a `@main` reusable workflow at all). The rule is
  about the PREFIX, not one file: the first version of this check looked only at
  `plugin-ci.yml` and so missed `plugin-release-sbom.yml@main` sitting beside it in the same
  repository — the release-side workflow that produces the SBOM and the attestations, where
  an unpinned call matters more rather than less. Separately, a `ci.yml` that calls
  `plugin-ci.yml` nowhere fails: a hand-rolled lane is the drift the reusable workflow exists
  to remove, and it does not gain a check on the day core ships one. The distinct refs found
  are recorded in the check's `details` — that is the fleet measurement's raw material.
  **The scan PARSES the workflow; it does not pattern-match it.** A `uses` counts only at
  `jobs.<id>.uses`, which is the only place a reusable-workflow call can live. The scanner went
  through three line-based drafts and each was defeated by a spelling it had not enumerated — a
  quoted key (`'uses':`), then a value inside a `run:` script, then a flow mapping
  (`tap: {uses: x}`) — which is the argument for parsing: enumerating YAML's legal spellings is
  the parser's job, and a check that misses one reports the absence of what it cannot see. The
  parse uses `compose` rather than `load`, so findings carry line numbers and no tag is ever
  constructed from an untrusted workflow file.

  **The two halves of this check have opposite safe directions, and a shared scanner inherits the
  stricter one.** For the pin half, over-reporting is noise and missing a caller is fail-open — a
  caller the scan cannot see is a bad pin it cannot report. For the presence half (*does this
  repository call the reusable lane at all?*) it is exactly reversed: over-reporting is fail-open,
  because a hand-rolled lane that merely echoes the string would satisfy it. Each line-based draft
  got one of the two directions right and the other wrong, which is why the requirement names them
  both rather than leaving the reasoning to the implementation.

  When no YAML parser is importable the check falls back to a line-based scan and **fails**,
  naming the files whose coverage was reduced. Not a warning: a warning leaves a non-strict run
  reporting `ok`, which makes an inconclusive pin check indistinguishable from a conformant one.
  A check that cannot examine every caller cannot make the claim it exists to make, so it reports
  inconclusive AS a failure. Findings the reduced scan did see are still reported — a bad pin it
  saw is still a bad pin.

- **`repo-caller-permissions`** — the job that calls `plugin-ci.yml` must grant
  `security-events: write` at JOB level. A called workflow cannot hold more permission than its
  caller granted, so a short grant does not fail a step: the whole run is refused before any job
  exists, surfacing as `startup_failure` with no job, no log and no plugin named — the most
  expensive shape of failure a lane can have, because the red looks like an outage rather than a
  defect. The grant is deliberately narrow: core's scanning job uploads SARIF to the Security tab
  and needs nothing else, and **`contents: write` is not wanted anywhere for scanning** — an
  earlier arrangement had the lane write to the dependency graph, which forced every caller to
  grant repository write for a reporting side effect. A **warning, ratcheting to a failure** once
  core's uploading job ships: a grant for a requirement that does not exist yet is noise, and after
  it ships a caller without the grant cannot run at all. **A lingering `contents: write` on the
  calling job is reported even when the narrow grant IS present** — otherwise a caller holding both
  reads as fully conformant, and the broad legacy grant survives the migration by being invisible
  in the change whose whole purpose is that nobody needs repository write for scanning. It is
  required while core still writes the dependency graph, so it is reported rather than failed, and
  the finding says to remove it in the same change that adds the narrow one.

- **`repo-dependency-pins`** — every third-party requirement in the repository-root
  `pyproject.toml` names exactly one release, except a range on a library tap's own lock pins that
  admits the locked version. Specified on its own in
  [Exact Third-Party Pins](#exact-third-party-pins) (`req-tap-plugin-validate-pins`), because its
  subject is the distribution the repository declares rather than its CI shell; it runs here, in
  repository scope, for the rollout reason that section gives.

**A property, not an artefact.** The pin check asks *is this pinned* and deliberately not *is
this the newest SHA*: a caller pinned to an older commit is conformant, and moving it forward
is a dependency-update job. This is the same distinction that decided a conformance checker
over a template differ — a template differ asks whether a repository still matches what
generated it (the stability of an artefact), a conformance checker asks whether it satisfies
the standard (a property of the output).

**Opt-in, on purpose.** The reusable per-repo CI already runs
`validate_plugin --strict` against the repository root (`plugin_subdir` defaults to `.`), and
`--strict` promotes warnings to failures. Enabled by default, these checks would therefore red
every plugin repository's lane on the day they shipped — before the fleet had been measured,
before a finding had been triaged into mechanically-repairable versus needs-judgement, and
before anyone had established that a repository deviating from the standard is wrong rather
than the standard being wrong about it. So `repo_scope` defaults to `False`, the flag is
`--repo`, and the measurement comes before the enforcement.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-validate-repo-1 | Opt-In Scope | In Development | Repository-scope checks run only when the caller passes `repo_scope=True` (`--repo`); the default check set is unchanged. | Keeps the reusable CI's `--strict` verdict unchanged until the fleet is measured. |
| req-tap-plugin-validate-repo-2 | Owner File Checked | In Development | A missing `CODEOWNERS` warns; one present with no owner rule fails. | C4 is deliberately unmet; the warning must not be promoted to an error without that ruling changing. |
| req-tap-plugin-validate-repo-3 | Lanes Checked | In Development | A missing `ci.yml` fails; a missing `nightly.yml` fails. | The nightly's ratchet fired at 24 of 24 and core's central sweep is retired, so absence means zero coverage. Who receives the red is still unruled (`tap#367`) — that is routing, not whether the lane must exist. |
| req-tap-plugin-validate-repo-4 | Pin Is A SHA | In Development | Any `jobs.<id>.uses` of a workflow under `unified-systems-com/tap/.github/workflows/` pinned to anything but a 40-character commit SHA fails — `plugin-release-sbom.yml` as much as `plugin-ci.yml`; separately, a `ci.yml` calling `plugin-ci.yml` nowhere fails. | Whether the SHA is the newest is deliberately not asked. |
| req-tap-plugin-validate-repo-6 | The Scan Parses | In Development | Callers are found by parsing the workflow to `jobs.<id>.uses`, not by matching a line; with no YAML parser the check falls back to a line-based scan and FAILS as inconclusive, naming the files whose coverage is reduced. | An inconclusive pin check must not read as conformant. |
| req-tap-plugin-validate-repo-8 | Caller Grants Every Permission The Lane Needs | In Development | The job calling `plugin-ci.yml` must grant the whole of `REQUIRED_CALLER_GRANT` — `contents: read` AND `security-events: write` — at job level. A missing `contents: read` FAILS (the lane's own jobs declare it, so the run is refused today, not once some future job ships); a missing `security-events: write` warns until core's SARIF-uploading job ships, then fails. A job declaring NO block inherits the workflow-level grant and is judged on that, which is a different state from granting nothing. Scopes are judged by COVERAGE, not equality: `contents: write` satisfies a `contents: read` requirement — the run starts — and is separately reported as an over-grant whose message says to NARROW it to `contents: read` rather than to remove it, wherever it is effective, inherited or at job level. GitHub's scalar shorthand `permissions: read-all` / `write-all` is a string rather than a map and grants that level on every scope. | A short grant refuses the whole run before any job exists. This requirement previously described `security-events: write` as the single permission a caller needs; that was false, and on 2026-09-29 eight repositories followed the over-grant warning literally, dropped `contents` entirely, and lost CI completely — zero jobs, no log, and a check set that reads as absent rather than failed. The check did not merely miss the shape: a test named `test_the_narrow_grant_passes` asserted it conformant. Corrected against the live fleet, which the fixed check now separates 8 failing from 16 passing with no false positives either way. Equality was then itself a defect of the same family: it hard-failed an inherited `contents: write` and both `*-all` shorthands, all of which GitHub runs — fail-closed, so never a bypass, but a check that reds a working repository is how the original breakage was instructed. Re-measured after the relaxation: 0 of 24 callers hard-fail. |
| req-tap-plugin-validate-repo-7 | Owner Precedence Is Modelled | In Development | The EFFECTIVE `CODEOWNERS` (first of `.github/`, root, `docs/`) declaring no resolvable owner rule fails, and rules at an ignored path do not rescue it; a ruleless file at an ignored path warns. An owner must resolve — `* @` is not ownership. | The two directions of the same mistake need opposite verdicts, which is why precedence cannot be avoided. |
| req-tap-plugin-validate-repo-9 | Nightly Probes The Ceiling, And Reports Unsteerably | In Development | A `nightly.yml` whose call of `plugin-ci.yml` passes no `harness_ref` resolving to `main` fails — a lane pinned at the declared floor re-answers `ci.yml`'s question on a clock. A nightly with no job holding `issues: write` WARNS and names the alternative (a central collector watching the org's runs), because withdrawing the reporter is a decision that has been made deliberately (`tap#439`). A reporter that identifies its own issue by TITLE ALONE fails; one whose `gh issue list` passes no `--limit`, or which declares no `concurrency:` group, warns. | The title is not the job's to own, so title-only matching lets a stranger's issue be closed or commented on by the bot — a write steered by text the bot did not author. The other two produce a duplicate issue by two different roads. |
| req-tap-plugin-validate-repo-10 | Waivers Carry Their Reason, Absence Does Not | In Development | A `.trivyignore` at the repository root with an entry that is not directly under a reason comment FAILS — the author-time mirror of `release_cve_gate.py --check-waivers`. A MISSING `.trivyignore` is never reported, and none is seeded. | Absence means nothing is waived, which is the state to want; reporting it teaches authors to create an empty file to silence a checker, and an empty ledger is indistinguishable from a repository that has never had to think about a CVE. Ruling George 2026-09-26 (Q94b/Q94c). It matters more now that the plugin gate blocks on unfixable findings too (Q94d): waivers are about to be written for the first time. |
| req-tap-plugin-validate-repo-11 | A Repository That Cuts Releases Attests Them | In Development | A repository carrying release-please configuration (`release-please-config.json` or `.release-please-manifest.json`) and no `.github/workflows/release-sbom.yml` FAILS; one whose `release-sbom.yml` calls no job whose `uses:` target is EXACTLY `unified-systems-com/tap/.github/workflows/plugin-release-sbom.yml` fails too, as does one that calls it but does not trigger on a tag push — or triggers on tag pushes whose filters cannot match a release tag, judged by whether every representative tag of the protected shape is covered by some filter (`PROTECTED_RELEASE_TAGS`); a filter using Actions syntax `fnmatch` cannot model (`!`, `**`, `+`) WARNS instead. Or one whose calling job does not grant `REQUIRED_RELEASE_GRANT` — `contents: read`, `id-token: write`, `attestations: write`. A calling job whose `if:` is decided FALSE by the file (`false`, `${{ false }}`, a comparison of two literals) fails, because the job never runs; one whose `if:` depends on the event WARNS, because the claim cannot be established by reading the file and refusing it would forbid a guard against releasing from a fork. A grant BROADER than the three scopes — `write-all`, or any other write the lane does not need — satisfies the requirement and warns, the same shape `-8` uses for `contents: write`: capability is what this asserts, narrowness is still worth saying. A repository declaring no releases is not reported, and a lane without release-please configuration is coherent (a hand-cut tag still reaches it). | The trigger is the DECLARATION, not a release: waiting for one makes the first release the detector, and the first release is the run nobody watches because it succeeds — the tag lands, the wheel publishes, and the only thing missing is evidence nobody has asked for yet. Measured 2026-09-29: 11 of 24 repositories carried no release lane and not one had ever released (`tap#892`). Pinning is deliberately NOT re-asserted here — `-4` owns it across the whole reusable prefix, and a second place to fix one rule is how the first version of that check came to miss `plugin-release-sbom.yml` altogether. The target is matched EXACTLY rather than by prefix, and the tag trigger is asserted, because neither presence of a lookalike path (`…/plugin-release-sbom.yml-disabled@<sha>`) nor a caller that only fires on `workflow_dispatch` attests anything — both would report this requirement as satisfied while it was false. An `on:` that cannot be parsed fails for the same reason, rather than passing. **The release-tag convention is NOT defined here — it lives in the org `tag-protection` ruleset (id `23794714`, source `unified-systems-com`, enforcement `active`), which protects `refs/tags/v[0-9]*.[0-9]*.[0-9]*` against deletion, update and non-fast-forward; this requirement only cites it.** That split is deliberate: encoding which glob counts as a release pattern here would put a second definition of "release tag" in the tree with nothing to arbitrate between them, the same reason pinning is left to `-4`. Capability is asserted rather than equality, so a repository spelling a working filter differently still passes; `v?.?.?` does NOT, because it misses `v0.12.2` (`tap#982`). Presence is likewise not capability: `plugin-release-sbom.yml` declares `permissions: {}` and its jobs take subsets of the three scopes above, so a caller granting less is refused at creation and publishes an unattested wheel regardless — and `-8` cannot cover it, keying on a different callee. Measured before asserting either: 24 of 24 repositories already carry `push:` with `tags:`, so it reds nothing. |
| req-tap-plugin-validate-repo-5 | Envelope Unchanged | In Development | Repository findings are ordinary `CheckResult`s with `path`-carrying messages; the result schema does not change. | A repair hook has the path it needs. |

### Exact Third-Party Pins
----
RID: `req-tap-plugin-validate-pins`

Status: `In Development`

A repository-scope check that every third-party library a plugin declares is pinned to one exact
release, so a library changes only when someone has run the plugin's tests against the new release.

#### Implementation

**Why.** A floating requirement hands the timing of a library change to the library's publisher.
`aws-core-tap` declared `boto3>=1.43.9`; botocore 1.44.4 was published on 2026-11-16 and the plugin's
CI went red overnight with no change in its repository. The maintainer ruled (2026-11-17) that
plugins should not be hit by floating library changes, and that a library is updated deliberately,
after the tests have run against it. Renovate (`rangeStrategy: "pin"` for third-party dependencies,
in the org's Renovate preset) proposes each new release as a pull request, which runs CI before the
release lands. This check is what stops a range from coming back between Renovate runs.

**What is read.** `[project].dependencies` in the repository-root `pyproject.toml`, each entry
parsed as a PEP 508 requirement (`packaging.requirements`). An entry passes when it is:

- an **exact pin**: exactly one version clause, `==` without a wildcard or `===`. Arbitrary equality
  (`===`) is a plain string match with no normalisation, so it can never admit more than `==` does;
  it is accepted because a requirement that matches one string cannot float. Extras and environment
  markers do not affect the verdict, so `nh3==0.3.7; python_version >= "3.14"` passes; or
- a **plugin distribution**, which keeps its range. A plugin's compatibility with a sibling plugin
  is a span that the sibling's releases move through, governed by the sibling's own `requires_tap`
  and release discipline. "Plugin distribution" is decided by `tap.plugin_identity.slug_for_dist_name`,
  the one inverse of the naming convention (`<slug>-tap`, legacy `tap-plugin-<slug>`), so a name the
  identity gates refuse is not exempt here either. The name is necessary, not sufficient: the
  repository's CI record must install it from the org (below); or
- a **range on a library tap itself declares** that admits the version tap's lock pins (below).

Anything else is a finding: a floor (`>=`), a range (`>=a,<b`), a compatible-release clause (`~=`), a
wildcard (`==1.*`), several clauses, a bare name, or a direct reference (`name @ url`). Each finding
names the requirement, says why it floats, and gives the fix in the requirement's own name
(`boto3>=1.43.9` → `boto3==<version>`, the release the plugin's tests last passed on), with Renovate
as the road that keeps it current. An entry that does not parse, a `pyproject.toml` that cannot be
read, and `dependencies` declared `dynamic` are reported the same way rather than passed: an entry
that cannot be read has not been shown to be pinned. No `pyproject.toml` (a legacy flat plugin) or
no dependencies is a pass with nothing to check.

`[project.optional-dependencies]` and dependency groups are not read. The boot installs neither,
so neither can change what runs in a deployment.

**Libraries tap's lock already pins keep a range.** Plugins share one Python environment with core,
and core's `uv.lock` already pins some of the libraries plugins use. Pre-boot installs each plugin
with its own `uv pip install`, which keeps an installed release that satisfies a range but replaces
it to satisfy an exact pin (`tap#1220`). For such a library an exact plugin pin is the one shape
that can silently move core's version, and a range is the shape that lets tap's lock decide. The
maintainer ruled (2026-11-17, aws-build Q76a) that the check accepts a range on any third-party
library tap itself declares, provided the range admits tap's locked version; org-bots PR #40 makes
Renovate leave the same libraries as ranges (`rangeStrategy: "replace"`), so the check and the bot
agree.

- **Which libraries.** Read from tap's own `uv.lock` beside the validator (`/app/uv.lock` in the
  image, `_tooling/uv.lock` in plugin-ci's jobs, which run the validator from a full core checkout
  and sync it `--no-install-project`, so there is no installed `tap` distribution to read metadata
  from). The set is the root `tap` package's `dependencies` plus the dependency groups a boot
  installs: `[tool.uv].default-groups` in tap's root `pyproject.toml`, or uv's default `dev` when
  that is unset, because the image and the entrypoint both run `uv sync --all-packages`, which
  installs the default groups. That is how `pyyaml` (in `dev` and `ci-tooling`, never a runtime
  dependency) is counted. `ci-tooling` is not counted on its own: a bare CI runner installs it, a
  boot never does. A transitive dependency in the lock (`urllib3`) is not counted either; it is
  there because of something tap declares, and leaves the lock without any decision about plugins.
  An unreadable root `pyproject.toml` counts no group, the narrower set. No hand-kept list: the set
  follows tap's lock. Read 2026-11-17 from `uv.lock` on `main`, it is the 15 runtime dependencies
  and the 11 `dev` libraries, which includes Renovate's three (`requests` 2.34.2, `nh3` 0.3.7,
  `pyyaml` 6.0.3) and more besides.
- **Admits the locked version.** The requirement's specifier must contain every version tap's lock
  records for the library (pre-releases included, since the locked version is what is installed).
  A bare name, a floor, `~=` and a wildcard all qualify when they contain it. A range that excludes
  it (`requests<2.30`) is reported, naming the locked version.
- **An exact pin of such a library is reported**, even when it equals the locked version, with a
  range that admits the lock as the fix. Equal today, it moves on the plugin's schedule (Renovate's
  `replace` rewrites an out-of-range pin to the new release's pin) while tap's lock moves on tap's;
  the day they differ, pre-boot replaces core's copy, which is the failure this exemption exists to
  prevent.
- **A lock that cannot be read withdraws the exemption.** A missing lock, one that does not parse,
  one without exactly one `tap` package, or one that declares a library it records no version for,
  falls back to requiring an exact pin for every library, and each finding says so. Fail closed: a
  range is never accepted on a lock nobody read.

**A plugin-shaped name is not enough: the repository's CI record must source it from the org.**
The `-tap` suffix (and legacy `tap-plugin-` prefix) stays the rule for recognising the org's own
plugins, but anyone can publish a package with that shape to an index, and on its name alone
`evil-tap>=1` would be exempt from pinning. The maintainer ruled (2026-11-17, aws-build Q77a) to keep
the naming rule and add a check that every plugin-shaped dependency is one of the org's
repositories. The check reads that from the repository's own CI boot record
(`tap_plugin/<slug>/boot/ci.boot.json`, `req-boot-bootstrap-ci-record`, the slug taken from the
repository's `[project].name`): it is offline, already in every plugin repository, declared with
its digest, and already obliged to close over `depends_on`, so it needs no list kept here. A
plugin-shaped dependency passes the source half when the record installs its slug
(`slug_for_dist_name`) and every entry for that slug is a `git` source at
`https://github.com/unified-systems-com/<repository>` (one path component, optional `.git` or
trailing slash) whose repository name carries the same slug, so a legacy `tap-plugin-<slug>`
repository still answers for `<slug>-tap`. A dependency the record does not install, one installed
from anywhere else (another owner or host, another org repository's slug, a non-`git` source), and
every plugin-shaped dependency of a repository whose record is missing or unreadable, or whose
`[project].name` is not a plugin name, is reported as unverified and is not exempt. It is the same
check id, on its own switch, `FIRST_PARTY_SOURCES_ENFORCED`, rather than `DEPENDENCY_PINS_ENFORCED`:
the two halves measure different things across the fleet and clear on different days, and one flag
would hold either ratchet to the other's stragglers. The org is named once, from `REUSABLE_PREFIX`.
Measured 2026-11-17 across the 32 unarchived `*-tap` repositories (each `pyproject.toml` and CI
record on `main`, read through the GitHub API and run through the check): 31 plugin-shaped
dependencies in 13 repositories, every one installed from the org by its repository's CI record, so
the source half flags nothing and its switch can be flipped whenever the maintainer chooses.
This verifies the repository's own declaration of where the dependency comes from; it does not
verify what an index serves under that name in a deployment, which the boot profile's sources
decide.

`check.details` sorts every entry into `pinned`, `first_party` (plugin-shaped and installed from the
org by the CI record), `first_party_unverified`, `core_locked` (an accepted range on a library
tap's lock pins) and `floating` (every other reported entry).

**Why repository scope.** The reusable per-repo CI runs the package checks with `--strict`, which
turns any warning into a failure, and runs `--repo` without it (`plugin-ci.yml`, the `repo-scope`
job): a repository-scope warning is reported on the run as an annotation and does not fail it.
That is the validator's existing warn-then-fail road, the one `repo-workflows` took for the nightly
lane and `repo-caller-permissions` takes for the SARIF grant. A per-plugin baseline in the style of
the edge-naming debt file was considered and rejected: the five floating repositories would have to
add a baseline before taking the core pin that carries this check, which is a red Renovate pull
request in each of them on the day core ships it.

**The ratchet.** `DEPENDENCY_PINS_ENFORCED` in `tap_plugins/validate/repo.py` selects the phase. While
it is `False` a floating requirement warns; once the fleet measures clean it is set to `True` in one
reviewed change, and the check refuses. Measured 2026-11-17 across the 32 unarchived `*-tap`
repositories (each repository's `pyproject.toml` on `main`, read through the GitHub API): 5 float, 2
already pin, 25 declare no third-party dependency. The flip is a code change rather than a date in
the code, so it reddens no lane on a morning nobody chose. Three of the five (`anchore-tap`
`requests>=2.34.2,<3`, `github-core-tap` `PyYAML>=6.0.2`, `stackarmor-vdr-tap` `nh3>=0.3.7`) are
ranges on libraries tap's lock pins and pass under `-7`. Of the other two, `aws-core-tap` has since
pinned (`boto3==1.44.4`, `botocore==1.44.4`), which leaves `sigstore-core-tap` (each `pyproject.toml`
on `main` read through the GitHub API and run through the check, 2026-11-17).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-validate-pins-1 | Exact Pin Passes | In Development | A third-party requirement with one `==` clause (no wildcard) or one `===` clause passes, with or without extras and environment markers. | A marker's own comparison operators are not version clauses. |
| req-tap-plugin-validate-pins-2 | Floating Requirement Reported | In Development | A floor, a range, `~=`, a wildcard `==`, several clauses, a bare name and a direct reference are each reported. The finding names the requirement, says why it floats, gives `<name>==<version>` as the fix, and points at Renovate's pull requests as the way the pin stays current. | |
| req-tap-plugin-validate-pins-3 | Plugin Distributions Keep Ranges | In Development | A requirement on a plugin distribution (`<slug>-tap`, legacy `tap-plugin-<slug>`) passes with any range once `-8` shows it is the org's, decided by `tap.plugin_identity.slug_for_dist_name`; a name that function refuses is not exempt. | One rule for "first-party", already used by the identity gates. |
| req-tap-plugin-validate-pins-4 | Nothing To Pin Passes, Unreadable Does Not | In Development | No `pyproject.toml`, or no `[project].dependencies`, passes. An unparseable requirement, an unreadable `pyproject.toml` and `dynamic` dependencies are reported, not passed. | An entry that cannot be read is not shown to be pinned. |
| req-tap-plugin-validate-pins-5 | Warns Until The Fleet Is Clean, Then Refuses | In Development | While `DEPENDENCY_PINS_ENFORCED` is false every finding is a warning; set true, the same findings fail the check. | Five repositories float as of 2026-11-17; Renovate's pinning pull requests clear them. |
| req-tap-plugin-validate-pins-6 | Repository Scope | In Development | The check is `repo-dependency-pins` and runs only with `repo_scope=True` (`--repo`), like every `repo-*` check. | The reusable lane's `repo-scope` job does not run `--strict`. |
| req-tap-plugin-validate-pins-7 | Libraries Tap's Lock Pins Keep A Range | In Development | A requirement on a third-party library tap itself declares (the root `tap` package's `dependencies` and boot-installed default dependency groups in tap's own `uv.lock`, not a hand-kept list) passes as `core_locked` when its specifier contains every version that lock records for it. A range excluding the locked version is reported, naming it; an exact pin of such a library is reported even when it equals the locked version, with a range admitting the lock as the fix; a range on a library tap does not declare (a transitive, or `ci-tooling` only) is reported as before; a direct reference is refused as before. When tap's lock cannot be read every library falls back to the exact pin, and each finding says so. | Maintainer ruling 2026-11-17 (aws-build Q76a). Pre-boot's per-plugin install keeps a release that satisfies a range and replaces one to satisfy a pin (`tap#1220`), so for these libraries the range lets tap's lock decide and the pin can move core's version. Matches Renovate's `rangeStrategy: "replace"` for the same libraries (org-bots PR #40). |
| req-tap-plugin-validate-pins-8 | Plugin Dependencies Are The Org's | In Development | A requirement on a plugin distribution keeps its range (`-3`) only when the repository's own CI record (`tap_plugin/<slug>/boot/ci.boot.json`, slug from `[project].name`) installs its slug and every entry for that slug is a `git` source at `https://github.com/unified-systems-com/<repository>` whose repository name carries the same slug; it is then `first_party`. Otherwise it is `first_party_unverified` and reported, naming the record: not installed (an index-only `evil-tap`), installed from another owner, host or slug, or from a non-`git` source; with no readable record, or a `[project].name` that is not a plugin name, every plugin-shaped dependency is reported as unverifiable, not passed. While `FIRST_PARTY_SOURCES_ENFORCED` is false the finding is a warning; set true, it fails the check, independently of `DEPENDENCY_PINS_ENFORCED`. | Maintainer ruling 2026-11-17 (aws-build Q77a): keep the naming rule, and close the gap where a stranger's package with a plugin-shaped name was exempt on its name alone. The CI record is offline and already closes over `depends_on`, so no list is kept. Measured 2026-11-17: 31 plugin-shaped dependencies in 13 of 32 repositories, none flagged. |

### Standalone CLI
----
RID: `req-tap-plugin-validate-cli`

Status: `Implemented`

Plugin validation is available as a standalone module-based CLI.

#### Implementation

The validator is invocable from the command line as:

```bash
python -m tap_plugins.validate_plugin /path/to/plugin
```

The CLI should:

- accept one plugin root path
- default to `structure`
- support `--json`
- support `--strict`
- support future-compatible `--level`
- print human-readable output by default

The CLI is intended for local development and CI use.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-validate-cli-1 | Module Entry Point | Implemented | Validation is runnable via `python -m tap_plugins.validate_plugin`. | |
| req-tap-plugin-validate-cli-2 | Single Path Argument | Implemented | The CLI accepts one required plugin root path. | |
| req-tap-plugin-validate-cli-3 | JSON Mode | Implemented | The CLI supports a machine-readable JSON output mode. | |
| req-tap-plugin-validate-cli-4 | Strict Mode | Implemented | The CLI supports `--strict`. | |

### Management Command
----
RID: `req-tap-plugin-validate-mgmt`

Status: `Implemented`

Plugin validation is also available as a Django management command.

#### Implementation

The management command is invocable as:

```bash
python manage.py validate_plugin /path/to/plugin
```

The management command is a thin wrapper around the shared validation service. It should not contain a second implementation of the validation rules.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-validate-mgmt-1 | Management Command Exists | Implemented | Validation is available as `manage.py validate_plugin`. | |
| req-tap-plugin-validate-mgmt-2 | Thin Wrapper | Implemented | The management command delegates to the shared validation service. | |

### Validation Output
----
RID: `req-tap-plugin-validate-output`

Status: `Implemented`

The validator produces both human-readable and machine-readable output.

#### Implementation

By default, the validator prints human-readable output suitable for a plugin author at a terminal.

With `--json`, the validator emits a structured result document containing:

- top-level run metadata
- overall pass/fail state
- summary counts
- per-check entries
- warnings and errors represented through those entries

The output should be verbose enough for debugging and CI diagnostics. A per-check model is required so callers do not lose detail.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-validate-output-1 | Human Output Default | Implemented | Default output is human-readable. | |
| req-tap-plugin-validate-output-2 | JSON Output Optional | Implemented | `--json` emits structured machine-readable output. | |
| req-tap-plugin-validate-output-3 | Per-Check Entries Required | Implemented | JSON output includes per-check entries, not only rolled-up summaries. | |

### JSON Schema Contract
----
RID: `req-tap-plugin-validate-schema`

Status: `Implemented`

Validator JSON output conforms to a published JSON Schema and is validated against it before emission.

#### Implementation

The validator publishes a JSON Schema under `tap_plugins/validate/` describing the result envelope for `--json` output.

When JSON output is requested:

- the validator constructs the result document
- validates it against the published schema
- emits the validated document

This keeps the validator honest and gives CI consumers a stable contract.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-validate-schema-1 | Schema Published | Implemented | A JSON Schema for validator output exists under `tap_plugins/validate/`. | |
| req-tap-plugin-validate-schema-2 | Output Self-Validated | Implemented | The validator validates its own JSON output against that schema. | |
| req-tap-plugin-validate-schema-3 | Stable Result Shape | Implemented | The schema defines a stable machine-readable result envelope. | |

### Strict Mode
----
RID: `req-tap-plugin-validate-strict`

Status: `Implemented`

Warnings may be promoted to failures.

#### Implementation

In default mode, warnings do not fail the validation run.

With `--strict`, any warning causes the run to fail. This is intended for CI or teams that want convention drift to be treated as a hard error.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-validate-strict-1 | Default Warnings Non-Fatal | Implemented | Warnings do not fail validation by default. | |
| req-tap-plugin-validate-strict-2 | Strict Promotes Warnings | Implemented | `--strict` causes warnings to fail validation. | |

### Help Output
----
RID: `req-tap-plugin-validate-help`

Status: `Implemented`

The validator provides a man-page-style help screen.

#### Implementation

The CLI should support `-h` and `--help` with output that reads like a concise man page, including:

- name
- synopsis
- description
- arguments
- options
- exit status
- examples

The management command should also surface matching option descriptions through Django's normal help system.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-validate-help-1 | CLI Help Exists | Implemented | `-h` and `--help` print a man-page-style help screen. | |
| req-tap-plugin-validate-help-2 | Management Help Exists | Implemented | The management command exposes corresponding help text. | |

### Exit Codes
----
RID: `req-tap-plugin-validate-exit`

Status: `Implemented`

The validator uses stable exit codes.

#### Implementation

In v0:

- `0` means validation succeeded
- `1` means validation failed
- `2` means usage or configuration error

Unsupported future levels should be treated as usage/configuration errors until implemented.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-validate-exit-1 | Success Exit Code | Implemented | Success exits with code `0`. | |
| req-tap-plugin-validate-exit-2 | Validation Failure Exit Code | Implemented | Validation failure exits with code `1`. | |
| req-tap-plugin-validate-exit-3 | Usage Error Exit Code | Implemented | Usage or configuration errors exit with code `2`. | |

### Future Work
----
RID: `req-tap-plugin-validate-future`

Status: `Proposed`

The following items are explicitly deferred:

- validating a directory of plugins in one invocation
- validating that manifest-declared model types have corresponding database tables and migration state required for plugin load
- richer machine-readable output variants beyond the v0 result schema
- **unifying enforcement across the source-tree and installed-metadata surfaces.** The `identity-coherence` (req-tap-plugin-validate-identity) and `declared-dependencies` (req-tap-plugin-validate-deps) checks enforce the same conventions that the pre-boot `conformance_gate` and `dependency_consistency_guard` (`tap/preboot.py`) enforce — the validator from the on-disk source tree at author time, the gates from installed distribution metadata at boot. Today the two surfaces re-derive those rules in parallel. The deliberate next step is to have the pre-boot gates *call* the validator's per-plugin checks (adding only the cross-plugin, whole-profile layer — install order, version bounds, profile-set membership — on top) so a single implementation is the source of truth and the two surfaces cannot drift. For declared-dependencies specifically there is now a third parallel surface — the per-commit `PluginDependencyConsistencyGuard` (`tap_plugins/guards/dependency_consistency.py`), the whole-repo CI twin of the author-time `declared-dependencies` check. This is intentionally deferred, not overlooked: the parallel enforcement is cheap and correct for now, and all the surfaces already share the lower-level primitives (`dist_name_for_slug`, `NAMESPACE_PACKAGE`, `tap.plugin_deps`), which bounds the drift risk — a single scanner is the common source of truth even before the entry points are unified.

- **third-party pin agreement across a profile.** `req-tap-plugin-validate-pins` checks one repository. Two plugins in one boot profile that pin the same library to different releases cannot both be satisfied, and pre-boot installs plugins one `uv pip install` at a time, so the later install replaces the earlier plugin's pin and exits 0 (observed 2026-11-17 with uv in the core image: `pa` pinning `idna==3.9`, then `pb` pinning `idna==3.10`, left `idna` at 3.10 and only `uv pip check` reported the break). The validator has no profile scope to run that comparison in; it belongs with the pre-boot gates, over the installed environment, and is deferred to its own issue.

These are future expansions of the validator, not requirements for the initial authoring workflow.
