# tap-cares Secrets Specification

## Philosophy

tap-cares secrets are local runtime inputs for collectors, receivers, emitters, actions, and other tap-cares capabilities that need sensitive material to interact with external systems.

v0 secrets are deliberately boring. Secret values live off-grid in a dedicated mounted secrets directory. tap-cares loads explicitly named JSON files from that directory into an internal scoped registry at Django startup. Runtime code resolves secrets through tap-cares helper functions rather than reading files directly or passing raw `scope:key` strings through capability code.

The grid may eventually know about secret references, health, usage, policy, and schema metadata. The grid does not store secret values in v0.

## Goals

|    |              |                                                                 |
| :---: | ---       | ---                                                             |
| 1. | Local-first   | Support local/offline deployments with secrets mounted into the TAP container |
| 2. | Obvious       | Make secret files visually unmistakable and easy to ignore in git |
| 3. | Controlled    | Route secret access through one tap-cares resolver and registry |
| 4. | Minimal       | Avoid premature vault, encryption, and schema infrastructure |
| 5. | Future-ready  | Leave room for on-grid Secret metadata and generated secret files |

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-cares-secrets-scope | [Secrets Scope](#secrets-scope) | Implemented | Secret material is off-grid runtime data |
| req-tap-cares-secrets-files | [Secret Files](#secret-files) | Verified | Recursive `*.secret.json` discovery under a configured secrets root |
| req-tap-cares-secrets-root-resolution | [Secrets Root Resolution](#secrets-root-resolution) | Verified | Exactly two canonical `TAP_SECRETS_ROOT` lookups — `settings.TAP_SECRETS_ROOT` inside Django, `tap/secrets_root.py` outside — every other consumer uses one of the two; literals live once; guard-pinned |
| req-tap-cares-secrets-resilient-load | [Resilient Load And Failure Surfacing](#resilient-load-and-failure-surfacing) | Verified | Bad files are recorded (not crash-raised); `required_for_boot` escalates to blocking; surfaced via system check + the `tap_health` secrets probe |
| req-tap-cares-secrets-shape | [Secret JSON Shape](#secret-json-shape) | Implemented | Minimal required JSON object fields |
| req-tap-cares-secrets-store-shape | [Secrets Store Shape](#secrets-store-shape) | Implemented | The store hosts exactly two declared file families; the loader reports strays (warn, never block) |
| req-tap-cares-secrets-registry | [Secret Registry And Resolution](#secret-registry-and-resolution) | Verified | Internal `ScopedRegistry` plus `SecretRef` / `resolve_secret` helpers |
| req-tap-cares-secrets-validation | [Consumer Validation](#consumer-validation) | Implemented | Consumers validate kind-specific secret data |
| req-tap-cares-secrets-redaction | [Redaction And Failure Behavior](#redaction-and-failure-behavior) | Verified | Secret material must not leak into logs or run records |
| req-tap-cares-secrets-masker | [Secret Masker](#secret-masker) | In Development | Every loaded secret value, in its encoded forms, is masked in every TAP log line, traceback included; records store scrubbed exception text; a static ratchet guards the paths no log scrub reaches |
| req-tap-cares-secrets-consumer-kinds | [Consumer-Defined Secret Kinds](#consumer-defined-secret-kinds) | Implemented | Kind `data` shapes are owned by consuming plugin/collector specs, not here |
| req-tap-cares-secrets-consumer-scoping | [Consumer-First Scoping](#consumer-first-scoping) | Implemented | `scope` names *who consumes* the secret (owner namespace = plugin `<slug>` / app / install-system label), not the provider; `kind` carries the type. Directories stay non-semantic |
| req-tap-cares-secrets-conditional-validation | [Conditional Validation Lives In Health Probes](#conditional-validation-lives-in-health-probes) | Implemented | Whether a secret is *needed* is per-consumer conditional logic owned by health probes, not a static declaration; tap_cares owns only generic file-level load/format |
| req-tap-cares-secrets-rotation | [Rotation Semantics](#rotation-semantics) | Implemented | v0 is restart-to-rotate; atomic reload / staleness / rotation-due are named-deferred |
| req-tap-cares-secrets-leak-guard | [Source-Control Leak Guard](#source-control-leak-guard) | Implemented | A committed `*.secret.json` (or an envelope-shaped file outside the mount) fails a CI-guarded scan — push-protection beyond `.gitignore` |
| req-tap-cares-secrets-credential-patterns | [Credential Pattern Guard](#credential-pattern-guard) | Implemented | Self-identifying credential shapes (`github_pat_…`, `AKIA…`, PEM armor) fail a hard-zero scan across **every** text file — the leak guard reads only `*.json` |
| req-tap-cares-secrets-precommit | [Pre-Commit Enforcement](#pre-commit-enforcement) | Implemented | Both leak scans run in `.githooks/pre-commit` over staged files, so a credential is refused before the commit object exists |
| req-tap-cares-secrets-history-audit | [History Audit Before Publication](#history-audit-before-publication) | Implemented | A repository may not change visibility to public until a full-history credential scan is clean — the tree being clean says nothing about the commits |
| req-tap-cares-secrets-size-guard | [Secret Size Guard](#secret-size-guard) | Verified | 1 MiB default ceiling per secret file, raised per-file via `metadata.max_bytes` — guards the dumb/malicious-oversize case while allowing a deliberately large secret |
| req-tap-cares-secrets-cross-scope-concern | [Cross-Scope Access Concern](#cross-scope-access-concern) | Implemented | Detective `CONCERN` tripwire — a plugin resolving the install-system `tap_plugins.source` scope emits a security `CONCERN`; the interim detective half of the deferred least-privilege enforcement |
| req-tap-cares-secrets-instance | [Instance Identity Across Envelopes](#instance-identity-across-envelopes) | Implemented | `x-tap-instance` marks name, address and per-instance fields; envelopes of one instance agree; `confirm_instance` checks the vendor's id across configurations (owner ruling IR5) |
| req-tap-cares-secrets-future-secret-model | [Future Secret BaseModel](#future-secret-basemodel) | Backlog | Future on-grid Secret metadata and file generation |
| req-tap-cares-secrets-future-encryption | [Future Encryption At Rest](#future-encryption-at-rest) | Backlog | Encrypted file format explicitly deferred |
| req-tap-cares-secrets-future-access-control | [Future Secret Access Control](#future-secret-access-control) | Backlog | `scope`'s least-privilege story is a naming convention today; investigate enforcing it so a caller can only resolve secrets it owns |

## Secrets Scope
----
RID: `req-tap-cares-secrets-scope`

Status: `Implemented`

Trace: `narrative` — the umbrella statement; the checkable substance lives in the sibling requirements

tap-cares secrets are off-grid runtime material loaded from the local filesystem. The secret registry is an in-process runtime registry, not TAP-managed graph state.

Secret values must not be stored in:

- TAP-managed node fields
- TAP-managed edge properties
- GRIFT batches
- CollectionJob results
- scheduler configuration
- plugin manifests
- source-controlled fixtures

On-grid objects may later store non-secret references such as `aws:prod-readonly`, but those references are not secret material.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-scope-1 | Off-Grid Material | Implemented | Secret values live outside the TAP grid in mounted files. | |
| req-tap-cares-secrets-scope-2 | References Only | Implemented | On-grid objects may store secret references, but not secret values. | First consumer: `RunConfiguration.secret_ref` (`req-tap-cares-runconfig-credential`, Proposed); still no on-grid `SecretReference` model. |
| req-tap-cares-secrets-scope-3 | No Direct File Reads | Implemented | Collectors and other consumers resolve secrets through tap-cares, not by reading secret files directly. | |

## Secret Files
----
RID: `req-tap-cares-secrets-files`

Status: `Verified`

The runtime secret root is configured by deployment settings, with a Docker Compose secrets mount as the expected local/container mechanism.

At Django startup, tap-cares scans the configured secrets root recursively. Directories are non-semantic and exist only to help operators organize multiple sets of secrets. Only files whose basename matches:

```text
<key>.secret.json
```

are loaded. Non-matching files are ignored. Dotfiles are ignored.

The `*.secret.json` suffix is mandatory so secret files are visually obvious and can be ignored by source control. The repository-level `.gitignore` must ignore `*.secret.json`. Example or template files must use a non-matching suffix such as `.secret.example.json`.

The file declares its canonical identity. Directory names do not contribute to identity. The basename `<key>` must match the JSON object's `key` field so humans browsing the mounted folder see the same local key that tap-cares registers.

Duplicate `scope:key` values are configuration errors even when they appear in different directories. Like other per-file faults they are recorded, not crash-raised, per the resilient-load contract (`req-tap-cares-secrets-resilient-load`).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-files-1 | Suffix is the discovery contract | Implemented | Only `*.secret.json` files are discovered; other suffixes and dotfiles are ignored. | |
| req-tap-cares-secrets-files-2 | Recursive, directories non-semantic | Implemented | Discovery recurses under the root; directory layout carries no meaning. | |
| req-tap-cares-secrets-files-3 | Secret files are gitignored | Implemented | The repository `.gitignore` ignores `*.secret.json`. | Cited by the leak guard as its bypassable-baseline premise. |

### Shared Resolver (Development)

The low-level mechanics of reading this store — discovering a `<key>.secret.json` by `scope`/`key` and validating the canonical envelope shape — live in the app-neutral `tap/runtime_secrets.py`, **not** in tap_cares. tap_cares is the *major* secrets manager: it owns the registry, the resilient-load report, the system check, the health probe, the basename/key match, and `required_for_boot` semantics, and it builds the rich `Secret` on top of the shared envelope. tap_auth resolves provider client credentials from the same store at settings-import time (before `tap_cares.ready()` runs) and so calls the shared resolver directly rather than importing tap_cares — keeping the two apps free of a cross-dependency. The resolver is import-safe (no Django settings access at import); each caller supplies the secrets root and re-wraps the resolver's neutral `RuntimeSecretError` in its own domain exception.

**Pluggable source seam (being added).** The resolver is disk-only today. `spec-tap-plugin-dependency-resolution.md` `req-tap-plugin-depres-sources` adds a source-provider seam so a manifest may route its *value* to an external store while its envelope stays disk-resident and TAP-owned: an optional `metadata.source` (absent ⇒ the built-in disk source, unchanged) plus a `metadata.source_ref` locator, dispatched to a provider discovered via the `tap.secret_sources` entry-point group (disk in core, cloud stores from a slim allow-listed distribution, e.g. `aws_secrets_source`). This does not change the required envelope fields, discovery, or the size/leak guards — see that spec for the seam design, trust-gating, and the AWS Secrets Manager worked example.

### Example Layout

```text
/run/tap-secrets/
  aws/prod-readonly.secret.json
  aws/dev-sandbox.secret.json
  github/fedramp-source.secret.json
```

### Multi-Session Host Convention

In the multi-session dev workflow (`specs/spec-dev-multisession.md`),
docker-compose.yml bind-mounts `./tap_secrets` (relative to each session's
worktree) into `/run/tap-secrets:ro`. `scripts/spawn-session.sh` provisions
that host path before `dc up` runs:

- If `$HOME/tap-secrets/` exists, the spawn script symlinks
  `<worktree>/tap_secrets -> $HOME/tap-secrets/` so a single host-side
  secrets directory feeds every session. `rm -rf` and `git worktree remove`
  do not follow the symlink, so despawn never touches the shared directory.
- Otherwise the spawn script creates an empty per-session directory; the
  loader no-ops cleanly and the operator can populate the session's
  `tap_secrets/` later. Despawn deletes any `*.secret.json` files it finds
  there — the despawn plan output flags this so a forgotten real secret is
  not silently nuked.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-files-1 | Recursive Discovery | Implemented | tap-cares recursively scans the configured secrets root at startup. | |
| req-tap-cares-secrets-files-2 | Secret Suffix | Implemented | Only `*.secret.json` files are loaded. | |
| req-tap-cares-secrets-files-3 | Git Ignore | Implemented | The repository ignores `*.secret.json`. | |
| req-tap-cares-secrets-files-4 | Directory Non-Semantic | Implemented | Directories help organization but do not define scope, key, or kind. | |
| req-tap-cares-secrets-files-5 | Basename Matches Key | Implemented | The filename's `<key>` portion must match the JSON object's `key` field. | |
| req-tap-cares-secrets-files-6 | Duplicate Guard | Implemented | Duplicate `scope:key` values are recorded as load failures (degraded unless `required_for_boot`), not crash-raised. | See `req-tap-cares-secrets-resilient-load`. |

## Secrets Root Resolution
----
RID: `req-tap-cares-secrets-root-resolution`

Status: `Verified`
Tags: `Security`

`req-tap-cares-secrets-files` made the low-level resolver import-safe by having "each caller
supply the secrets root" — sound layering that left *who supplies the root* unspecified. The
2026-08 derive-the-same-fact-twice audit (#3) found the vacuum filled by five independent
inline resolutions: management commands restating `settings or env or "/run/tap-secrets"` in
full, `tap_cares.apps` restating a defensive variant, and the settings-free sites each reading
the env var themselves. Independent resolutions of *where credentials come from* can diverge
per entry point — for a secrets surface, that is not tolerable drift.

**The contract: exactly two canonical lookups, one per world** — an intentional duplicate
pair, tagged `TAP-KNOWN-DUPE(secrets-root)` at both sites per `req-tap-known-dupes`
(`specs/spec-tap-known-dupes.md`): the env read exists twice by design because settings-free
callers cannot import settings, and the tag makes each side point at its partner.

- **Inside Django: `settings.TAP_SECRETS_ROOT`.** Unchanged, and deliberately in
  `settings.py`'s house style (`os.environ.get("TAP_SECRETS_ROOT", "/run/tap-secrets")`):
  settings.py is the one file that projects environment variables into Python variables, and
  this variable follows the same pattern as every other. Every Django-side consumer
  (management commands, app `ready()` hooks, loaders) reads `settings.TAP_SECRETS_ROOT` —
  never the env var, never a literal.
- **Outside Django: `tap/secrets_root.py`.** A stdlib-only leaf (the same import-safety
  discipline as `tap/runtime_secrets.py`) owning the env-var name and the read:
  `resolve() -> Path | None`, env-or-None, **no default**. The settings-free callers apply
  their own documented unset-policies at their own edges:
  - `tap/preboot.py` — None ⇒ "no source-credential store", proceed (public sources only).
  - `tap_auth/providers/secrets.py` — settings when configured (test overrides), else
    `resolve()`, else raise `ProviderError` (it runs mid-settings-import; a provider
    without a resolvable store is a hard error).
  - The HOST tools — `tap/boot_pointer.py` (stage-0 fetch), `tap/dev_workspace.py`
    (`--dev-plugins` derivation), `tap/install_credentials.py` (the install-credential
    preflight) — share one GnuPG-style order: `--secrets-root` flag > env > home default
    `~/tap-secrets`, spelled once as `tap.secrets_root.for_host_tool()` with the literal in
    `host_default()`. Shared rather than per-edge since 2026-08-27: a preflight that resolved
    the store differently from the step it predicts would give a worthless verdict
    (`req-tap-plugin-arch-source-secret-7`).

**Prior-art grounding (2026-08-12 sweep).** Supervised-runtime secret stores are
*injection-first*: systemd credentials (`$CREDENTIALS_DIRECTORY`, consumer carries no
default), SPIFFE (`SPIFFE_ENDPOINT_SOCKET` as the sole well-known contract), Vault Agent
(operator-configured sink). Docker Swarm is the fixed-well-known-path school
(`/run/secrets`). TAP's container resolution is env-first with a Docker-school fallback that
equals what compose injects anyway. Host-side operator tools (GnuPG `--homedir` >
`GNUPGHOME` > `~/.gnupg`; pass) are the flag > env > home-default school the TAP host
tools already follow.

**Named deferral (`req-sec-honest-risk`).** The systemd school would drop the in-container
default entirely (env unset ⇒ no credentials). TAP keeps it because settings.py is uniformly
dev-first — every env var there carries a dev default, including higher-stakes ones
(`SECRET_KEY`, `DATABASE_URL`). Making this one variable injection-required alone buys
inconsistency, not safety. The right unit of change is a **production strictness pass**
flipping the whole settings env family to injection-required at once; when that lands, the
container default here drops with the rest.

The boot-time `required_secrets` preflight is a fail-fast operator-UX gate, not a security
boundary — necessity truth is owned by per-consumer health probes
(`req-tap-cares-secrets-conditional-validation`) — and it consumes `settings.TAP_SECRETS_ROOT`
like any other Django-side consumer.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-root-resolution-1 | Caller supplies the root | Implemented | The resolver is import-safe (no Django) and returns the configured root or None — never a guess. | |
| req-tap-cares-secrets-root-resolution-2 | Settings projection agrees with the leaf | Implemented | The Django settings projection and the low-level resolver derive the same answer. | One fact, one derivation. |

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-root-resolution-1 | Two Canonical Lookups Only | Implemented | The `TAP_SECRETS_ROOT` env var is read in exactly two files: `tap/settings.py` and `tap/secrets_root.py`. Guard-pinned. | |
| req-tap-cares-secrets-root-resolution-2 | Django Consumers Use Settings | Implemented | Every Django-side consumer reads `settings.TAP_SECRETS_ROOT`; none re-reads the env var or restates a default. | Kills the audit-#3 triple restatements. |
| req-tap-cares-secrets-root-resolution-3 | Settings-Free Edges Own Their Unset-Policy | Implemented | Settings-free callers use `tap.secrets_root.resolve()` (env-or-None, no default); each caller's unset behavior (proceed / raise / host-default) is applied and documented at its own edge. The HOST-tool edges share one policy — `for_host_tool()` (flag > env > `~/tap-secrets`) — because a preflight must resolve the same store as the step it predicts. | preboot / providers / the host tools. |
| req-tap-cares-secrets-root-resolution-4 | Literals Live Once | Implemented | `"/run/tap-secrets"` appears in Python only in `tap/settings.py`; the host default `~/tap-secrets` only in `tap/secrets_root.host_default()` (moved there from `boot_pointer` 2026-08-27, when a second host tool had to agree with it). Guard-pinned. | Compose/docs/help-strings excepted. |
| req-tap-cares-secrets-root-resolution-5 | Strictness Pass Deferral Named | Implemented | The in-container default's removal is tied to the future whole-family production strictness pass, not done piecemeal. | systemd-school alignment, deferred. |

## Resilient Load And Failure Surfacing
----
RID: `req-tap-cares-secrets-resilient-load`

Status: `Verified`

Secret loading at Django startup is **resilient, not crash-fast**. A single
malformed, mis-keyed, invalid-token, or duplicate secret file must never abort
`django.setup()` and crash-loop the instance — doing so kills the very surfaces
(`manage.py`, `manage.py health`, a shell) an operator needs to diagnose and fix it.

Instead the loader registers every valid file and records each bad file as a
non-secret `SecretLoadFailure` (source path, redacted structural reason, the
`scope:key` when determinable, and the file's `required_for_boot` flag) in a
process-wide `secret_load_report`. Exactly one fault still raises: a `root`
that exists but is not a directory — a gross mount/deploy misconfiguration of
the root itself, not a per-file fault.

**One load, three readers.** The single report populated in
`TapCaresConfig.ready` is consumed by three independent surfaces, separating
*validation* (strict, at the gate) from *process startup* (resilient):

| Reader | Degraded failure | `required_for_boot` failure |
| --- | --- | --- |
| `tap_cares` system check (`manage.py check`, `runserver`, validation gate) | `Warning` `tap_cares.W001` | `Error` `tap_cares.E001` — fails the build |
| `tap_health` secrets probe (running instance; WSGI/ASGI runs no checks) | `degraded` | `unhealthy` |
| boot | proceeds | refuses |

The `required_for_boot` boolean (see Secret JSON Shape) is what escalates a
recorded failure from degrade to blocking. It is read from the file's
`metadata` — best-effort even from a malformed-but-parseable file, since a bad
file can still self-declare that its failure must block standup; only a literal
`true` escalates. A file too broken to parse at all degrades (it cannot be
proven required) and is still recorded loudly.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-resilient-load-1 | Failures recorded, never raised | Implemented | A malformed, mis-keyed, or invalid secret file is recorded as a failure; startup continues. | |
| req-tap-cares-secrets-resilient-load-2 | required_for_boot escalates | Implemented | A failing secret marked `required_for_boot: true` is a blocking failure. | |
| req-tap-cares-secrets-resilient-load-3 | Unflagged failures degrade | Implemented | A failing secret without the flag degrades the report without blocking boot. | |

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-resilient-load-1 | No Crash-Loop | Implemented | A per-file load fault is recorded in `secret_load_report`, never raised, so startup does not crash-loop. | Non-directory root is the sole still-raising case. |
| req-tap-cares-secrets-resilient-load-2 | Failure Record Shape | Implemented | Each failure carries source path, redacted reason, optional `scope:key`, and `required_for_boot`; no secret material. | |
| req-tap-cares-secrets-resilient-load-3 | Blocking Escalation | Implemented | A failure whose file declared `required_for_boot: true` is blocking; others degrade. | |
| req-tap-cares-secrets-resilient-load-4 | System Check Surface | Implemented | The `tap_cares` check emits `E001` for blocking failures and `W001` for degraded ones. | Fails `manage.py check` / the validation gate. |
| req-tap-cares-secrets-resilient-load-5 | Health Surface | Implemented | The `tap_health` secrets probe (via `run_health()` / `manage.py health`) reports `unhealthy` on a blocking failure and `degraded` otherwise. | Covers running instances where system checks do not run; the unauthenticated `/healthz` was parked (`req-tap-health-exposure-4`). |

## Secret JSON Shape
----
RID: `req-tap-cares-secrets-shape`

Status: `Implemented`

Each v0 secret file must contain one JSON object with these top-level fields:

| Field | Required | Description |
| --- | :---: | --- |
| `scope` | Yes | Scoped registry scope, e.g. `aws` |
| `key` | Yes | Local key within the scope, e.g. `prod-readonly` |
| `kind` | Yes | Consumer-defined secret kind, e.g. `aws_static_access_key` |
| `description` | Yes | Free-form operator note explaining what this secret is and why it exists |
| `data` | Yes | Secret material object consumed by capability-specific code |
| `metadata` | No | Non-secret operator metadata useful for diagnostics |

v0 tap-cares validates only the minimal structural shape needed for registration. It does not validate kind-specific schemas.

#### Reserved metadata: `required_for_boot`

`metadata.required_for_boot` is a reserved boolean (default `false`). It
declares the *consequence of this file failing to load*, not a property of the
secret — chosen as an explicit boolean rather than an opaque policy enum so its
full meaning is visible at the file. When `true`, a load failure for this file
is **blocking** (fails the build / 503s health); when absent or `false`, a
load failure merely **degrades** the instance. It governs the present-but-
malformed (and duplicate) case; an entirely absent secret is handled at run
time by `resolve_secret` (`req-tap-cares-secrets-redaction-3`). When present it
must be a boolean (a non-boolean is itself a structural load failure). See
`req-tap-cares-secrets-resilient-load`.

#### Reserved metadata: `max_bytes`

`metadata.max_bytes` is a reserved positive integer that **raises** this file's
size ceiling above the 1 MiB default (`req-tap-cares-secrets-size-guard`). It is
raise-only — it cannot lower the default — and a non-positive-integer value is a
structural load failure. Absent, the default applies.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-shape-1 | Required fields enforced | Implemented | A file missing a required top-level field is recorded as malformed. | |
| req-tap-cares-secrets-shape-2 | data must be an object | Implemented | A non-object `data` value is recorded as malformed. | |
| req-tap-cares-secrets-shape-3 | Basename matches identity | Implemented | The file's basename must agree with its declared scope/key. | |
| req-tap-cares-secrets-shape-4 | Duplicate identity recorded | Implemented | A duplicate `scope:key` across the tree is recorded as a failure. | |

### Example

```json
{
  "scope": "aws_core",
  "key": "prod-readonly",
  "kind": "aws_static_access_key",
  "description": "Read-only AWS credentials used by the TAP aws_core collector.",
  "data": {
    "access_key_id": "AKIA...",
    "secret_access_key": "...",
    "region": "us-east-1"
  },
  "metadata": {
    "account_id": "123456789012",
    "required_for_boot": false
  }
}
```

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-shape-1 | JSON Object | Implemented | A secret file contains exactly one JSON object. | |
| req-tap-cares-secrets-shape-2 | Declared Identity | Implemented | The object declares `scope` and `key`. | |
| req-tap-cares-secrets-shape-3 | Kind Declared | Implemented | The object declares a `kind` string for consumer-side validation. | |
| req-tap-cares-secrets-shape-4 | Description Required | Implemented | The object includes free-form `description` text explaining the secret. | |
| req-tap-cares-secrets-shape-5 | Data Object | Implemented | The object includes a `data` object containing the secret material. | |
| req-tap-cares-secrets-shape-6 | No Kind Schema In Core | Implemented | tap-cares v0 does not ship or enforce kind-specific schemas. | Consumers validate their own shapes. |
| req-tap-cares-secrets-shape-7 | Required-For-Boot Flag | Implemented | `metadata.required_for_boot`, when present, is a boolean declaring that a load failure for this file is blocking. | See `req-tap-cares-secrets-resilient-load`. |

## Secrets Store Shape
----
RID: `req-tap-cares-secrets-store-shape`

Status: `Implemented`

The secrets store (the mounted root) legitimately hosts exactly **two declared file
families**, each derived from its owner rather than restated:

1. `<key>.secret.json` envelopes — the loader's discovery contract
   (`req-tap-cares-secrets-files`), spelled once as `SECRET_SUFFIX` in
   `tap/secret_naming.py`.
2. The exported dev-passkey **public** record — `DEV_PASSKEY_RECORD_RELPATH` in
   `tap/secret_naming.py` (moved down from `tap_auth.passkey.dev_record`, which
   re-exports it). It is deliberately NOT a `*.secret.json`: the passkey spec
   (`spec-tap-auth-passkey-v0.md`, Dev Bootstrap) keeps it outside the secret-file
   loader's glob because it is a public, integrity-protected record, not a
   confidential envelope.

Anything else in the store is a **stray**, and the loader reports it at load time
(the store-shape relief valve). The threat the valve exists for is the quiet one: a
real secret saved with the wrong suffix is invisible to discovery — it never loads,
never fails a probe by name, and sits inert until someone copies it somewhere less
safe. Reporting is **warn-only, never boot-blocking**: OS junk (`.DS_Store`)
regenerates whenever a file browser touches the store, and a red that cries wolf
trains operators to ignore red. Redaction discipline applies twice over: the LOG
carries only the stray *count* — a stray's name is unknown content that may itself
embed credential material, so names never enter the log stream (CodeQL
`py/clear-text-logging`, hardened on PR #105) — while the returned list names paths
*relative to the store root* only (never file content, never the absolute host
path) for operator-local surfaces such as `manage.py health`.

The repo-side scanners are the complementary half: the store is *sanctioned*
territory the leak/pattern/naming scanners never walk (`DEFAULT_EXCLUDE_DIRS` in
`tap/source_scan.py`); the scary case — secret material OUTSIDE the store — is
theirs (`req-tap-cares-secrets-leak-guard`,
`req-tap-cares-secrets-credential-patterns`). The valve covers the inside; the
scanners cover the outside; neither reads the other's territory.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-store-shape-1 | Two Families Only | Implemented | A store file is conforming iff it matches `SECRET_SUFFIX` or equals `DEV_PASSKEY_RECORD_RELPATH`; both derive from `tap/secret_naming.py`, never restated. | |
| req-tap-cares-secrets-store-shape-2 | Strays Warn, Never Block | Implemented | Stray files are reported at load time as a warning; boot proceeds regardless. | |
| req-tap-cares-secrets-store-shape-3 | Relative Paths Only | Implemented | The stray report names store-relative paths only — no content, no absolute host path. | |

## Secret Registry And Resolution
----
RID: `req-tap-cares-secrets-registry`

Status: `Verified`

tap-cares exposes an internal `secret_registry` backed by TAP's existing `ScopedRegistry` pattern. The registry value is a rich runtime object, not a raw dictionary, so label/description/kind/source-path metadata travels with the secret while the generic registry stays unchanged.

Consumers should use typed helpers rather than raw strings:

```python
ref = SecretRef(scope="aws_core", key="prod-readonly")
secret = resolve_secret(ref)
```

`SecretRef` is the stable non-secret reference shape. `resolve_secret(...)` returns a runtime `Secret` object that exposes metadata and secret data to trusted runtime code. Direct access to `secret_registry` is reserved for the secrets subsystem and tests.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-registry-1 | Rich runtime object | Implemented | The registry holds `Secret` objects whose repr omits data and metadata; refs qualify as `scope:key`. | Never a raw dict. |

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-registry-1 | Scoped Registry | Implemented | Secrets are loaded into a dedicated `ScopedRegistry`. | |
| req-tap-cares-secrets-registry-2 | Rich Runtime Object | Implemented | Registry values carry `SecretRef`, `kind`, `description`, `data`, optional metadata, and source path. | |
| req-tap-cares-secrets-registry-3 | SecretRef Helper | Implemented | Runtime code can pass `SecretRef` objects instead of raw `scope:key` strings. | |
| req-tap-cares-secrets-registry-4 | Resolver Helper | Implemented | `resolve_secret(ref)` is the public access path for secret consumers. | |

## Consumer Validation
----
RID: `req-tap-cares-secrets-validation`

Status: `Implemented`

Trace: `narrative` — a deliberate non-centralization ruling; consumers own kind-specific validation

Kind-specific validation belongs to the consumer that understands the external system. tap-cares v0 does not centralize secret schemas because plugins and collectors will define many different secret shapes.

A consumer that requires AWS static credentials must validate that a resolved secret has the expected `kind` and required `data` fields before using it. Invalid consumer-specific shape fails the run visibly.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-validation-1 | Core Minimal Validation | Implemented | tap-cares validates only registration-level shape. | |
| req-tap-cares-secrets-validation-2 | Consumer Owns Kind Validation | Implemented | Consumers validate `kind` and `data` requirements before use. | `require_secret_kind(...)` accepts a consumer-owned JSON Schema. |
| req-tap-cares-secrets-validation-3 | Visible Invalid Shape | Implemented | A malformed-for-consumer secret fails the capability run with a structured redacted error. | |

## Redaction And Failure Behavior
----
RID: `req-tap-cares-secrets-redaction`

Status: `Verified`

Secrets must not leak through logs, exceptions, run records, debug payloads, or rendered UI. tap-cares should provide a recursive redaction helper for structured diagnostics. At minimum, keys containing sensitive words such as `secret`, `token`, `password`, `private_key`, or `credential` are redacted.

Missing secrets do not prevent TAP from starting and do not remove collector capability nodes. A run that requires a missing secret fails visibly with a structured, redacted error in the run record. A *malformed* secret behaves the same way for non-blocking files — it is recorded, the instance degrades, and a run that needs it fails at run time — extending this missing-secret philosophy to bad files rather than crash-looping startup (`req-tap-cares-secrets-resilient-load`).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-redaction-1 | Sensitive keys redacted recursively | Implemented | Values under sensitive-named keys are replaced at any nesting depth. | |
| req-tap-cares-secrets-redaction-2 | Input never mutated | Implemented | Redaction returns a deep copy; the caller's structure is untouched. | |

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-redaction-1 | Redaction Helper | Implemented | tap-cares provides a helper to redact secret-shaped values from structured diagnostics. | |
| req-tap-cares-secrets-redaction-2 | No Secret Logs | Implemented | Secret material is never intentionally logged or persisted in run records. | Enforced by consumer discipline and redaction helpers. |
| req-tap-cares-secrets-redaction-3 | Missing Secret Run Failure | Implemented | Missing required secrets fail the run visibly rather than failing registration or startup. | `resolve_secret(...)` raises at runtime; consumers record failures. |

## Secret Masker
----
RID: `req-tap-cares-secrets-masker`

Status: `In Development`

Owner ruling 2026-11-28 (cares-config r15, Q12). Redaction by key name and by the values a caller
passes catches what reaches it, and a credential that a plugin or a library echoes into an exception
reached the task queue's log and its failure table anyway. The masker closes that by registering
every secret value once, where it is loaded, and scrubbing at the sinks. Prior art: Airflow's
secrets masker, extended to scrub the finished log line (so a traceback's whole chain is covered)
and to the encoded forms a library prints.

- **Registration.** Every envelope TAP builds (`tap.runtime_secrets.SecretEnvelope`, and a
  `tap_cares` `Secret`) registers every string leaf of its `data`. A plugin registers a credential
  it mints at run time (a session token, an OAuth access token) with `tap.secret_masker.mask_value`.
  Only strings are registered; there is no minimum length. A value shorter than 8 characters is
  still masked, and warned about once, naming its envelope and field, never the value (owner
  ruling 2026-11-28).
- **Forms.** Each value is masked as itself, URL-encoded (`quote`, `quote_plus`), JSON- and
  `repr`-escaped, base64 (standard and URL-safe, padded or not), and hex (lower and upper case,
  contiguous or as space-separated byte pairs, as a library's debug dump prints bytes; a value that
  a 16-byte dump line splits is not matched); a `user:secret` pair in one
  mapping, the user half named like a user (`username`, `client_id`, `access_key_id`, ...), is
  masked in the same forms, which covers an HTTP Basic header. A value of 8 characters or more is
  also masked as the block-aligned middle of its base64 encoding starting 1 or 2 bytes into a block,
  which covers a password inside `base64(user:password)` for a user under any key: at most the
  bytes it shares a block with the user, and its last partial block, stay readable (owner ruling
  2026-11-28, cares-config Q15b; the GitHub Actions runner does the same). Each line of a
  multi-line value (a PEM body) of 8 characters or more, other than PEM armor, is masked on its own.
- **Shapes.** Beside the registered values, the issuer-prefixed credential shapes of
  `tap.credential_patterns` (`github_pat_`, `ghp_`, `AKIA`, `xox?-`, ...) and a whole PEM
  private-key block are masked by pattern, registered or not (Q15c).
- **Labels.** Each mask names what it hid, never the value: `***REDACTED(<kind>.<field>)***`,
  `***REDACTED(runtime)***` for a value passed to `mask_value`, or the shape's name (Q15e).
  Overlapping matches are merged first, so two secrets that share text leave no tail.
- **Not secret, explicitly.** A value is masked unless its kind's data schema marks the property
  `"x-tap-secret": false` (a host, a scheme, a CA bundle the liveness check needs). No key-name
  list decides it. A value that is secret in any envelope stays masked.
- **Sinks.** Every log record is masked as it is made: a log-record factory
  (`tap.secret_masker.install_record_masking`, installed by settings and by
  `tap.logging.configure_script_logging`) masks its message with its arguments, its traceback with
  the whole exception chain and its stack, so a handler writes those masked whenever it was
  attached and whatever its formatter. A traceback that holds a secret replaces the exception on
  the record (`exc_text` masked, `exc_info` removed), so a handler that formats the exception itself
  gets nothing raw. A record with nothing to mask is left exactly as it was. Outside the factory's
  reach: attributes `extra=` adds after it runs, and a record built without it (`logging.LogRecord`,
  `logging.makeLogRecord`); TAP's own handlers mask those in the finished line. A record that cannot be formatted is written as its masked parts, rather than letting
  `logging.Handler.handleError` print the raw message and arguments, and a masker failure writes
  only the logger's name and source location and never fails the call that logged it (owner ruling 2026-12-07, MK1:
  per-handler scrubbing replaced, since a factory covers every handler at once). The `tap` log
  formatter (`tap.secret_masker.ScrubbingFormatter`, every TAP logger's one handler and the
  settings-free entry points' stderr handler) masks the finished line again, a second layer. An uncaught
  exception, in the main thread or another, prints its traceback scrubbed
  (`tap.secret_masker.install_excepthooks`, installed by settings and by the settings-free entry
  points `tap.preboot`, `tap.initialize` and `tap.product_image`). A run record stores exception text only through
  `safe_exception_text`. The queue stores the text in its own table and the worker keeps the
  exception, so a task never hands the queue the exception that escaped it (owner ruling
  2026-12-05, Q62a/Q62b). Every CARES run task (collector, emitter, abort clean-up) runs inside one
  queue boundary (`tap_cares.queue_boundary.at_queue_boundary`). Whatever escapes it, of any class,
  an interrupt or a shutdown included, is replaced by a fresh exception of the same class, or, where
  that class cannot be built from them, its nearest base class that can be, built only from its
  scrubbed arguments: a string scrubbed by the masker and the run's redact values, a number or None
  kept (a `SystemExit` keeps its integer code), anything else replaced by its scrubbed `repr`. A
  group's children are replaced the same way. The copy carries scrubbed notes and nothing else: no
  traceback, no cause or context, and no attribute, whether in the instance dict,
  in `__slots__` or in a built-in field such as `AttributeError.obj` or `OSError.filename`. A
  constructor can attach a traceback, a cause or a context before it returns, so every copy, a
  group's children at every depth included, has all three cleared through `BaseException`'s own
  descriptors and its context suppressed, and a copy or child still holding one is withheld. The
  abort clean-up registers its envelope's values with the boundary before it builds the capability
  class, so a failure raised while building it is masked with them. Its
  context is cleared after the raise, so an exception the caller is handling is not attached to it,
  and the boundary's own frame holds neither the boundary nor the original once it raises. When
  the copy cannot be made clean, its text is withheld under the nearest built-in class; an
  interrupt or a shutdown that arrives during the scrub, a constructor's included, wins as a
  text-free copy of its own class. Nothing is swallowed, so a worker still stops as it was told to.
- **Not covered**, by design and documented for plugin authors (`manage-secret`): a value
  transformed before it is printed (hashed, signed, truncated, split other than by line), a run-time
  credential with no issuer prefix that is not passed to `mask_value`, a non-string secret, and
  output that bypasses logging. A minted credential stays masked for the life of the process (Q15f:
  until the counts are measured; retiring one trades a leak for speed).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-masker-1 | Values Registered At Load | In Development | Building an envelope or a `Secret` registers every string leaf of its data; `mask_value` registers a run-time credential; a field its kind's schema marks `"x-tap-secret": false` is left readable (when several components declare one kind, only while every schema declared for it marks the field so; an explicit empty schema marks none), any other is masked in every listed form, its shifted base64 forms and its lines included; the listed credential shapes are masked unregistered. | `tap/tests/test_secret_masker.py` |
| req-tap-cares-secrets-masker-2 | Log Lines Scrubbed | In Development | Every TAP logger, and every settings-free entry point's, writes through the scrubbing formatter; a registered value in a message, its args or any exception of a logged traceback's chain is masked in the line, in a record that cannot be formatted, and in an uncaught exception's traceback. | |
| req-tap-cares-secrets-masker-3 | Secret Data Never Printed | In Development | A `Secret`'s data, an `EmitterConfig`'s `secret_data` and any dataclass field holding a credential print without their values in a repr or str. | |
| req-tap-cares-secrets-masker-4 | Secret-Flow Ratchet | In Development | A static guard flags, in functions holding secret material or calling plugin code, a raw re-raise, a logged traceback and exception text used without a sanitizer, and a secret-named dataclass field that prints; the flagged set equals its baseline, which ratchets toward zero. | `tap/guards/secret_flow.py` |
| req-tap-cares-secrets-masker-6 | Short Values Warned, Still Masked | In Development | A registered value shorter than 8 characters that its kind has not marked `"x-tap-secret": false` is still masked, and is warned about once per kind and field, naming its envelope (`scope:key`), kind and field and never the value. | Owner ruling 2026-11-28 (cares-config Q14): a short value is most likely an unmarked setting whose masking rewrites every log line. |
| req-tap-cares-secrets-masker-5 | Scrubbed Run Failures | In Development | A collector, emitter or clean-up task that fails stores only scrubbed exception text on its record and raises to the queue only a fresh scrubbed copy of what escaped, never the original and never chained to it (`req-tap-cares-secrets-masker-10`). | |
| req-tap-cares-secrets-masker-7 | Every Record Masked | In Development | Settings and every settings-free entry point install a log-record factory that masks each record as it is made: its message with its arguments, its traceback with the whole exception chain, and its stack. A handler attached at any time, with any formatter, therefore writes those masked; a traceback holding a secret leaves no raw exception on the record. A record with nothing to mask is left exactly as it was; one that cannot be formatted is written as its masked parts; a masker failure writes only the logger's name and source location, never the message, its arguments or the exception, and never raises. `extra=` attributes and records built without the factory are outside it; TAP's own handlers mask the finished line. | Owner ruling 2026-12-07 (MK1), replacing cares-config Q15d/Q17a: per-handler scrubbing at boot and the `tap_cares.W002` check are removed, since one factory covers every handler, attached before or after boot. |
| req-tap-cares-secrets-masker-8 | Runtime Output Scanned In CI | In Development | The `core_ci` line runs gitleaks, in the gate profile, over what the booted instance wrote (the web container's log, and a dump of its run records and task-queue tables, `tap_cares` and `steady_queue`), after the test lane, and fails on a finding. | Q15c. The tree scan (`secret-scan`) and this scan share one pinned install (`.github/actions/install-gitleaks`). |
| req-tap-cares-secrets-masker-9 | Labelled Masks | In Development | A mask names the kind and field of the value it hid, `runtime` for a value passed to `mask_value`, or the credential shape's name, and never any part of the value; overlapping matches become one mask. | Q15e. |
| req-tap-cares-secrets-masker-10 | Queue Failure Text Masked Whatever The Class | Implemented | Failure text the task queue records for a run (the failure row and the exception its worker keeps) is masked with the run's redact values and the masker, whatever the exception's class. What escapes a run task is never handed on: the worker always receives a fresh copy of its class, or of its nearest base class where its own cannot be built from the scrubbed arguments, built only from those arguments (a `SystemExit` keeps its integer code, an interrupt stays an interrupt), with scrubbed notes, a group's children copied the same way, and nothing else: no traceback, no cause or context (an exception its caller is handling, or one its constructor attached, included; every copy and every group child at every depth is cleared, and one still holding any is withheld; that final check runs no code the copy's classes supplied, reading through BaseException's own descriptors after every step that can, so a getter cannot reattach a link it has already passed, and a class overriding how a traceback, cause, context or a group's children are read is withheld), and no attribute in the instance dict, in `__slots__` or in a built-in field such as `AttributeError.obj` or `OSError.filename`. The abort clean-up's envelope values reach the boundary before the capability class is built. Neither the task body's frames nor the boundary, a run handle or the original are reachable from it. When the copy cannot be made clean, the text is withheld under the nearest built-in class, and an interrupt raised during the scrub reaches the worker as a text-free copy of its own class. | `tap_cares/tests/test_queue_boundary.py`; `test_scheduler_fault_matrix.py` I11 on emitter, collector and clean-up tasks, and with the masker emptied so only the run's redact values know the value. |

## Consumer-Defined Secret Kinds
----
RID: `req-tap-cares-secrets-consumer-kinds`

Status: `Implemented`

Trace: `narrative` — the mechanics-vs-kinds ownership split; each side's substance is specified elsewhere

The secrets subsystem is kind-agnostic. `tap_cares` owns the *mechanics* —
`*.secret.json` discovery, the in-process registry, `SecretRef` /
`resolve_secret`, the `require_secret_kind` validation harness, redaction, and
string-keyed `kind` dispatch — and enumerates **no** kind-specific `data`
fields.

The *shape* of a given kind's `data` (its fields, which are required, and the
JSON Schema it validates against) is defined and owned by the consuming plugin
or collector spec. The consumer supplies that schema at its own boundary via
`require_secret_kind(secret, "<kind>", data_schema=<consumer schema>)`
(`req-tap-cares-secrets-validation`). Adding a new secret kind is therefore a
consumer-side spec + schema change, not an edit to this spec.

The reference example is the AWS static-credentials kind
(`aws_static_access_key`), owned by the aws_core plugin's
`spec-aws-core-secrets.md` (its aws-static secret requirement; the plugin and
its specs now live in the aws_core plugin repo). It was previously enumerated
here as a local aws-static requirement; that requirement and its ACIDs were
relocated to `aws_core` when this ownership boundary was made explicit, so the
generic subsystem carries no AWS-specific shape.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-consumer-kinds-1 | Subsystem Owns Mechanics | Implemented | File discovery, registry, resolution, `require_secret_kind`, redaction, and string `kind` dispatch are `tap_cares`-owned and kind-agnostic. | |
| req-tap-cares-secrets-consumer-kinds-2 | Consumer Owns Shape | Implemented | A kind's `data` fields and validation JSON Schema live in the consuming plugin/collector spec and are supplied to `require_secret_kind(..., data_schema=...)`; this spec enumerates none. | `data_schema` is a caller-supplied parameter, not a `tap_cares` constant. |
| req-tap-cares-secrets-consumer-kinds-3 | Reference Example | Implemented | `aws_static_access_key` is owned by the aws_core plugin's `spec-aws-core-secrets.md` (its aws-static secret requirement); this spec links it as the example, not the definition. | Relocated from this spec's former local aws-static requirement. |

## Consumer-First Scoping
----
RID: `req-tap-cares-secrets-consumer-scoping`

Status: `Implemented`

The `scope` field names **who consumes** a secret — the owning plugin/service — **not** which
provider issued the credential. The store is organized by consumer, not by credential type. This is
the axis-separation that keeps the store legible as it grows: a single provider (`github`) can serve
several consumers, and one consumer can hold credentials from several providers, so keying by
consumer is stable where keying by provider is not.

- **`scope` = the consumer's canonical namespace.** For a plugin, that is its **`<slug>`** — which
  rides the slug's conformance-gated uniqueness (`req-tap-plugin-arch-slug-register`,
  `doc-plugin-slug-load-bearing`), so the secret namespace inherits collision-freedom for free. The
  slug alone is already globally unique, so the `tap_plugin/` Python-package prefix is redundant in the
  secret namespace and is omitted (`github_core`, not `tap_plugin/github_core`). For a core app or an
  install *system*, it is the app/system label (`tap_auth`, `tap_cares`, `tap_plugins.source`).
- **`scope` is a flat, opaque label** under the canonical scoped-token grammar
  (`tap.registry.SCOPED_TOKEN_PATTERN`: ASCII alphanumerics plus `_.-`, no `/`) — shared with the
  collector registry and the pre-boot resolver, so the grammar cannot drift across read paths. A
  compound label uses `.` (`tap_plugins.source` = "the source subsystem of the install system"), not a
  path separator: `scope` is a namespace key, never a filesystem path. Keeping it flat also keeps it a
  clean key the deferred least-privilege enforcement can bind to
  ([Future Secret Access Control](#future-secret-access-control)).
- **`kind` still carries the credential *type*** (`github_pat`, `aws_static_access_key`). Location and
  type are orthogonal axes: **the `scope` says who uses it; the `kind` says what it is.** So two
  consumers can hold the same `kind` under different `scope`s, each validating with its own
  `data_schema` (`req-tap-cares-secrets-consumer-kinds`).
- **Infrastructure credentials belong to the app that consumes them, not to a plugin.** The plugin
  *source-install* credential (the git PAT the pre-boot installer uses) is owned by the install
  system, so its `scope` is `tap_plugins.source` — **not** under a plugin's `<slug>`. A plugin must never
  be able to resolve the credential that installs its siblings.
- **This is a convention on the `scope` *value*, not a change to `req-tap-cares-secrets-files-4`.**
  Directories stay non-semantic: the `scope`/`key` *fields* remain authoritative (recursively
  discovered), and the directory layout only mirrors `scope` for human navigation. `key` still
  matches the basename (`req-tap-cares-secrets-files-5`).

**Legacy — migrated 2026-07-03.** The former `github/collector` and `aws/boto_collector` secrets were
*provider-first* (`scope` = provider). They are now consumer-first (`github_core/collector`,
`aws_core/boto_collector`): the file's `scope` field, its `SecretRef` callsite, and the file location
were updated together. There is no dual-support window — `scope` is authoritative (recursively
discovered), so code and envelope move atomically. `auth` (an app, not a plugin) was deliberately left
as-is. The install-system credential was realigned from `tap_plugins/source` to `tap_plugins.source`
when the token grammar was centralized and made flat (2026-07-04): the same infra-not-a-plugin meaning,
now a valid scoped token on every read path (the pre-boot resolver previously accepted the `/` while the
tap_cares registry rejected it — the two-loader drift that degraded the secret's registry view).

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-consumer-scoping-1 | Scope Is The Consumer | Implemented | `scope` names the owning consumer's canonical namespace, not the issuing provider. | |
| req-tap-cares-secrets-consumer-scoping-2 | Namespace Form | Implemented | Plugins scope under their `<slug>` (bare — the slug is already globally unique, so the `tap_plugin/` package prefix is omitted); core apps / install systems under the app/system label. `scope` is a flat opaque token (`SCOPED_TOKEN_PATTERN`, no `/`); a compound label uses `.` (`tap_plugins.source`), not a path separator. | |
| req-tap-cares-secrets-consumer-scoping-3 | Kind Carries The Type | Implemented | The credential type stays in `kind`; it is orthogonal to `scope`. Same `kind`, different `scope`s, per-consumer `data_schema`. | |
| req-tap-cares-secrets-consumer-scoping-4 | Infra Is App-Owned | Implemented | An infrastructure credential is scoped to the app that consumes it (e.g. `tap_plugins.source`), never under a plugin's namespace. | Least privilege: a plugin cannot resolve its siblings' install credential — a naming convention today; enforcement is [Future Secret Access Control](#future-secret-access-control). |
| req-tap-cares-secrets-consumer-scoping-5 | Directory Stays Non-Semantic | Implemented | This is a convention on the `scope` value; `req-tap-cares-secrets-files-4`/`-5` are unchanged (fields authoritative, basename==key). | |
| req-tap-cares-secrets-consumer-scoping-6 | Legacy Migration | Implemented | The former provider-scoped `github/collector`, `aws/boto_collector` are now consumer-first (`github_core/collector`, `aws_core/boto_collector`), migrated 2026-07-03. | Fields + `SecretRef` callsites + file moves; `auth` left as-is. `tap_plugins/source` → `tap_plugins.source` (flat-grammar realign, 2026-07-04). |

## Conditional Validation Lives In Health Probes
----
RID: `req-tap-cares-secrets-conditional-validation`

Status: `Implemented`

Whether a given secret is *needed* is not a static fact that can be written down once — it is a predicate over a consumer's configuration and grid state. The github collector pulling only public repos needs no token; the aws collector used only to ingest GRIFT files from another service, or to model a system on the design dimension, needs no credentials; an auth provider needs its `oidc_client` secret only when that provider is configured. A flat "expected secrets" list cannot express "required *if* …" without becoming a logic engine.

TAP already has that logic engine: the `tap_health` probe system (`spec-tap-health-v0.md`). So TAP does **not** maintain a static expected-secret declaration — no on-grid `SecretReference` table in v0 (that stays [Future Secret BaseModel](#future-secret-basemodel)), and no code-level required-secret list. **Conditional necessity is evaluated by the consuming app's own health probe**, reusing its existing self-test logic where it has one. The probe runs the consumer's own conditional check and validates presence + shape against the kind schema the consumer owns — which is also where the "validate known kinds earlier" goal is satisfied: a malformed *present* AWS or OIDC secret is reported at health time, before the consumer's next run, not as a mystery failure later.

**Division of labor (the boundary):**

- **`tap_cares` + `tap/runtime_secrets` (necessity-agnostic, generic):** file discovery, envelope load/format validation, and surfacing a *present-but-malformed* file — via the `secrets` health probe and the resilient-load system check (`req-tap-cares-secrets-resilient-load`). This layer never opines on whether a given secret is *needed*.
- **Per-consumer health probe (auth, each collector — owned by the consumer that knows its own config/state):** conditional necessity ("do I even need a key, given how I'm configured?") + presence + kind-shape. Reuses the consumer's offline self-test as the single source of truth so boot-time and runtime checks cannot drift.

`required_for_boot` (`req-tap-cares-secrets-shape-7`) stays **narrow** and must not be conflated with this: it means "if this file is *present* and fails to load, that failure is blocking." It does **not** mean "this file must exist." Conditional must-exist is the probe's job.

The auth providers health probe (`spec-tap-auth-v0.md` `req-tap-auth-providers`) is the worked reference; collectors mirror it through the `CollectorBase` offline self-test.

**Boot-profile declaration composes with this rule, not against it.** `req-boot-required-secrets` (`spec-tap-boot-v0.md`, Proposed) lets a boot profile declare the secrets its composition requires. That is not the static list this section forbids: the forbidden shape is **TAP itself** keeping a global expected-secret inventory (code-level or on-grid). A profile is one operator's config-as-code (`req-boot-trust`) declaring its own composition's dependencies — the same "the declaration IS the requirement" contract as the install path's per-source `credential` key (`req-tap-plugin-arch-source-secret-5`) — with conditionality carried structurally by which population steps are enabled, not by a logic engine. `tap_cares` stays necessity-agnostic (this layer neither reads nor enforces the declaration); `tap_boot` owns that contract, and per-consumer probes/self-tests remain the runtime authority for conditional necessity and liveness.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-conditional-validation-1 | Necessity Is Conditional | Implemented | Whether a secret is needed is a per-consumer predicate over config/state, not a static declaration; TAP keeps no static expected-secret list and no on-grid `SecretReference` in v0. | Profile-declared `required_secrets` (`req-boot-required-secrets`) is one composition's config-as-code, not a TAP-kept list — see the composition note above. |
| req-tap-cares-secrets-conditional-validation-2 | Probe Ownership | Implemented | The consuming app's health probe evaluates conditional necessity + presence + kind-shape, reusing its offline self-test as the single source of truth. | Auth is the reference; collectors mirror via `CollectorBase`. |
| req-tap-cares-secrets-conditional-validation-3 | Generic Layer Stays Necessity-Agnostic | Implemented | `tap_cares`/`tap.runtime_secrets` own only discovery + format + present-but-malformed surfacing; they never opine on necessity. | |
| req-tap-cares-secrets-conditional-validation-4 | required_for_boot Stays Narrow | Implemented | `required_for_boot` means "a present-but-broken file blocks boot," never "this file must exist." | Prevents conflation with conditional presence. |

## Rotation Semantics
----
RID: `req-tap-cares-secrets-rotation`

Status: `Implemented`

**v0 contract: restart to rotate.** Secrets are read exactly **once per process, at startup** — `tap_cares` loads the mount into `secret_registry` in `ready()`, and `tap_auth` resolves provider secrets even earlier, at settings-import. A change to a secret file on disk therefore has **no effect on a running process**. To rotate a secret: replace the file on the mount, then restart the process (container).

This is acceptable for v0 and is written down deliberately rather than left implicit. It matches TAP's broader restart-to-reload posture (no external cache; code changes already require a restart) and the rotation cadence of dev and early single-tenant deployments is low enough that a restart is cheap. Prior art points the other way for later: Kubernetes mounted-secret volumes update *eventually*; AWS/Vault emphasize caching, TTLs, leases, rotation, and revocation. TAP does none of that yet, by choice.

**Named-deferred (the risks left open, deliberately):**

- **Atomic in-process reload** — re-read the mount into the registry without a restart.
- **Staleness detection** — source `mtime` / content digest so the instance can know its in-memory value has diverged from disk.
- **Health surfacing** — a probe reporting a loaded secret as `stale` (differs from disk) or `rotation_due`. (The `rotation_due` notion is coupled to rotation existing; it is *not* built ahead of it.)
- **Vault-style lifecycle** — TTL / lease / revocation and short-lived credential exchange (relates to the short-lived-credentials backlog and [Future Secret BaseModel](#future-secret-basemodel)).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-rotation-1 | Read once per process | Implemented | Secrets load into the registry exactly once, at startup. | |
| req-tap-cares-secrets-rotation-2 | Restart is rotation | Implemented | No runtime reload API exists; rotating a credential means restarting the process. | The v0 contract, stated as a limit. |

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-rotation-1 | Restart To Rotate | Implemented | Secrets load once at process startup; rotating a secret requires replacing the file and restarting the process. | The documented v0 contract. |
| req-tap-cares-secrets-rotation-2 | No Hot Reload | Implemented | A change to a secret file does not affect a running process; there is no in-process reload in v0. | Stated as an explicit limitation, not a gap. |
| req-tap-cares-secrets-rotation-3 | Staleness Detection | Proposed | Detect that an in-memory secret has diverged from disk (mtime/digest). | Backlog |
| req-tap-cares-secrets-rotation-4 | Rotation Health Surface | Proposed | A health probe surfaces `stale` / `rotation_due`. | Backlog; gated on rotation existing. |
| req-tap-cares-secrets-rotation-5 | Atomic Reload / Lifecycle | Proposed | In-process atomic reload and vault-style TTL/lease/revocation. | Backlog |

## Source-Control Leak Guard
----
RID: `req-tap-cares-secrets-leak-guard`

Status: `Implemented`

The repository `.gitignore` ignores `*.secret.json` (`req-tap-cares-secrets-files-3`), but an ignore rule is bypassable (`git add -f`) and does nothing about a real secret renamed to dodge the suffix. The leak guard is **push-protection beyond ignore**, modeled on GitHub secret-scanning / push-protection: a scan that refuses to let a secret enter version control in the first place. It keeps secret *values* out of source control, the same way `req-tap-cares-secrets-scope` keeps them off the grid.

The scan is a CI-guarded `pytest` surface, mirroring the log-site-token and JSON-filename scanners (`tap.runtime_secrets` hosts the scan logic; `tap/tests/` is the enforcement). It is a **filesystem walk** (no git dependency, so it runs in-container like the sibling scanners) over the repository tree's `*.json` files, **excluding** vendored/cache dirs and the live secrets mount (`tap_secrets` — a gitignored symlink to the off-grid store). It fails on:

1. **Any `*.secret.json` file** — a secret file in the tree. High-signal, zero false positives.
2. **Any `*.json` file whose content is envelope-shaped** — a top-level object carrying the full canonical secret envelope (`scope` + `key` + `kind` + `data`) — outside allowed locations. Allowed: test fixtures/scaffolding and explicit `*.secret.example.json` templates. This catches a real secret renamed to evade the `.secret.json` suffix.

A hit is therefore either a committed leak or a stray real secret a developer dropped in the tree outside the mount — both must be removed (and the credential rotated). This surface is registered in the Validation Map (`spec-dev-validation.md`). It is enforced both per-commit (`.githooks/pre-commit`, `req-tap-cares-secrets-precommit`) and in CI (`pytest`).

This guard covers *envelope-shaped* material only, and only in `*.json`. Raw credentials in any other file type are the sibling `req-tap-cares-secrets-credential-patterns` guard's job; the two are complementary and neither subsumes the other.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-leak-guard-1 | No Secret Files In The Tree | Implemented | A `*.secret.json` file anywhere in the scanned tree fails the scan. | Push-protection beyond `.gitignore`. |
| req-tap-cares-secrets-leak-guard-2 | No Disguised Secrets | Implemented | A file whose content is the canonical secret envelope fails, outside test fixtures and `*.secret.example.json` templates. | Catches suffix-evasion. |
| req-tap-cares-secrets-leak-guard-3 | Mount + Vendored Dirs Excluded | Implemented | The walk excludes the live secrets mount (`tap_secrets`) and vendored/cache dirs, so the legitimate off-grid store is never flagged. | |
| req-tap-cares-secrets-leak-guard-4 | Map-Registered Surface | Implemented | The guard has a row in the `spec-dev-validation.md` Validation Map. | Co-change discipline. |

## Credential Pattern Guard
----
RID: `req-tap-cares-secrets-credential-patterns`

Status: `Implemented`

The leak guard (`req-tap-cares-secrets-leak-guard`) is structural and reads only `*.json`. That leaves an entire class uncovered: a raw token pasted into a `.py`, `.md`, `.sh`, `.yml` or `.env`, or a PEM private key — a GitHub App signing key, for instance — dropped in as a `.pem`. Neither the envelope scan nor `.gitignore` (which globs `*.secret.json`) sees any of it. This guard walks **every text file** in the tree for credential shapes that identify themselves.

**Issuer prefixes, not entropy — and this is an evidence-based choice, not a preference.** A full-history `gitleaks` run over this repository on 2026-07-22 (1,198 commits) returned 13 findings, *all* from its entropy-based `generic-api-key` rule and *all* false positives: log-site-id constants, an AWS `OriginAccessControlId` in a test fixture, `s3cret-pw-xyz` in a superuser test, and `authz denied:` lines in committed log samples. Entropy cannot distinguish "opaque identifier" from "credential" in a codebase whose fixtures are full of the former. The patterns here key on the issuer's own prefix and length instead (`github_pat_`, `gh[pousr]_`, `AKIA`/`ASIA`, PEM armor, `xox[baprs]-`, `AIza`), which is self-identifying and matched **zero** of the 874 text files in the tree.

That zero is what licenses a **hard zero** rather than a ratcheting baseline. Every other ceiling guard in this repo carries a baseline of accepted debt; this one must not, because an accepted-debt list of leaked credentials is not a coherent object. New matches fail, full stop.

**What it deliberately does not catch** (`req-sec-honest-risk`): AWS *secret* access keys, database passwords, and bare high-entropy strings with no distinguishing prefix. Those are entropy problems and belong in the per-push `gitleaks` CI step, where a human triages. This surface is the fast exact layer and does not claim to be a general secret scanner. Saying so here is the point — a guard that implied full coverage would be worse than one that admits its edge.

A documentation example or test vector that must show a real-looking token may carry the `TAP-CREDENTIAL-OK` marker on the same line — the narrow, review-visible escape hatch, mirroring `# noqa: TAP-LOG-ID`.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-credential-patterns-1 | All Text Files Scanned | Implemented | The walk covers every decodable UTF-8 file, not just `*.json`. | Closes the leak guard's file-type blind spot. |
| req-tap-cares-secrets-credential-patterns-2 | Self-Identifying Shapes Only | Implemented | Patterns key on issuer prefix + length; no entropy heuristic. | Evidence: 13/13 entropy findings were false positives. |
| req-tap-cares-secrets-credential-patterns-3 | Hard Zero, No Baseline | Implemented | Any match fails; there is no accepted-debt baseline file. | Deliberate divergence from the ceiling-ratchet guards. |
| req-tap-cares-secrets-credential-patterns-4 | Masked Failure Output | Implemented | Failure output masks the matched body, keeping the issuer prefix only. | CI logs are themselves a disclosure surface. |
| req-tap-cares-secrets-credential-patterns-5 | Reviewable Exemption | Implemented | A line carrying `TAP-CREDENTIAL-OK` is skipped. | Same idiom as `# noqa: TAP-LOG-ID`. |
| req-tap-cares-secrets-credential-patterns-6 | Mount + Vendored Dirs Excluded | Implemented | The walk excludes `tap_secrets` and vendored/cache/coverage dirs. | The legitimate off-grid store is never scanned. |

## Pre-Commit Enforcement
----
RID: `req-tap-cares-secrets-precommit`

Status: `Implemented`

Trace: `non-python` — .githooks/precommit_secret_scan.py

Both leak scans previously ran only as `pytest` guards, which meant a credential was caught *after* the commit object existed and possibly after it was pushed to a branch. For a repository whose history is destined to become public that is the wrong side of the line: rewriting history is far more expensive than refusing the commit. The `secret-leak` guard's own docstring described it as "push-protection" and said it "fails the commit" — a comment asserting a guarantee the implementation did not provide.

`.githooks/pre-commit` closes it — for developers who have installed the hooks. Installation is a deliberate per-clone act (`scripts/hooks-install`, offered by `spawn-session.sh` and runnable directly; `req-dev-localexec-consent`), because `.githooks/` is code this repository runs on a contributor's own machine. A developer who declines keeps full coverage — the `gitleaks` CI job and the `secret-pattern` / `secret-leak` guards are the enforcement surface — and loses only the pre-commit catch, which is the one layer acting *before* the commit object exists. It scans **staged content only** — via `git diff --cached` — so it is fast enough to keep, and it imports `tap.credential_patterns` and `tap.runtime_secrets` directly with no Django configured.

A client-side hook is bypassable (`git commit --no-verify`), which is exactly why the CI guards remain the authority. The hook is the cheap early catch, not the enforcement boundary; claiming otherwise would repeat the error it fixes.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-precommit-1 | Staged Content Scanned | Implemented | The hook scans staged blobs, not the working tree. | Catches exactly what is about to be committed. |
| req-tap-cares-secrets-precommit-2 | Filename + Pattern Scans Run | Implemented | The staged-`*.secret.json` filename rule and the full credential-pattern scan both run. | |
| req-tap-cares-secrets-precommit-5 | Envelope-Content Scan Is CI-Only | Implemented | The envelope-shape scan is NOT in the hook — it needs `jsonschema`, absent on a bare host. Stated in the hook, not hidden. | `secret-leak` guard still enforces it. |
| req-tap-cares-secrets-precommit-6 | Fails Loud Without python3 | Implemented | A missing interpreter blocks the commit rather than passing silently. | A no-op scanner reads as green. |
| req-tap-cares-secrets-precommit-3 | Install Is A Human Decision | Implemented | The hook runs only where a developer has installed `.githooks/` (`scripts/hooks-install`, per-clone). Declining loses the early catch, never coverage. | Was "No Setup Required" until 2026-08-28, when silent activation was retired (`req-dev-localexec-consent`). Code that runs on a contributor's machine is opted into, not defaulted on. |
| req-tap-cares-secrets-precommit-4 | Not The Authority | Implemented | Bypassable by design; the CI guards remain enforcing. | Documented, not implied. |

## History Audit Before Publication
----
RID: `req-tap-cares-secrets-history-audit`

Status: `Implemented`

Trace: `process` — a completed, human-triaged pre-publication audit; the record is the artifact

A clean working tree says nothing about the 1,198 commits behind it. Once a repository is public its history is cloned and indexed permanently, so a credential committed and later removed is still disclosed — and rotation after the fact is the only remedy. Publication is therefore gated on a **full-history** scan, not a tree scan.

The audit runs `gitleaks git` over the complete object graph. Findings are triaged by a human — the entropy rules that make it useful here are the same ones that make it noisy, and the triage record belongs with the decision. The scan **must not** be run from a git worktree with the object store unmounted: doing so exits 0 having read nothing, which is a false green (observed 2026-07-22, and the reason this requirement names the failure mode explicitly).

**Audit record.** Core repository `tap`, full history at `7fb1c06a`, scanned 2026-07-22: 13 findings, all triaged false positives, **no real credentials**. The 16 evicted plugin repositories carry history extracted from this monorepo and are **not yet audited** — each requires its own clean scan before its visibility changes.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-history-audit-1 | Full History, Not Tree | Implemented | The scan covers all commits, not the checked-out tree. | A tree scan cannot clear a history. |
| req-tap-cares-secrets-history-audit-2 | Gate On Visibility Change | Implemented | No repository becomes public without a clean, triaged audit. | Publication is irreversible. |
| req-tap-cares-secrets-history-audit-3 | False-Green Guarded | Implemented | The scan must run where the git object store is readable; a worktree with an unmounted `.git` exits 0 having scanned nothing. | Observed failure, 2026-07-22. |
| req-tap-cares-secrets-history-audit-4 | Per-Repository | Proposed | Each evicted plugin repository needs its own audit. | Core done; 16 plugin repos outstanding. |

## Secret Size Guard
----
RID: `req-tap-cares-secrets-size-guard`

Status: `Verified`

A single secret file is size-checked before it is trusted: `tap/runtime_secrets` rejects a file larger than **1 MiB** (`DEFAULT_SECRET_MAX_BYTES`) unless the file **raises its own ceiling** with an optional `metadata.max_bytes` field (a positive integer). The effective limit is the larger of the default and the declared value, so the field is **raise-only** — it cannot lower the default or reject a sub-default file. A consumer that legitimately needs a large secret (a future collector consuming a deliberately big credential blob) opts in by declaring `metadata.max_bytes` on that secret file; everything else is guarded at 1 MiB against an accidental or malicious oversize file (a misnamed log, a runaway write, a bad paste).

The override lives in the secret file's `metadata` (it travels with the secret and the loader reads it anyway), so the guard is uniform across both load paths with no per-caller wiring:

- `load_secret_envelope` — the **bulk-load path** the tap_cares loader uses for every discovered secret — honors the per-file `metadata.max_bytes` override.
- `find_secret_file` — tap_auth's small-reference-secret discovery path — applies the fixed 1 MiB cap to each candidate *before* reading it, so discovery cannot slurp an oversized file; the file it returns is already within the cap.

**Threat model (named, honest).** The secrets mount is operator-controlled, so this guard targets the *dumb/accidental* oversize case, not a hostile actor who already controls the mount (such an actor would simply supply malicious credential *values*). It is not a hard DoS defense: on the override path a file over the default is read once before its declared ceiling is checked. A **pre-read absolute ceiling** that fails truly pathological files (multi-GB) before any read is the general `req-tap-json-size-guard` on `load_json_file`, deferred there.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-size-guard-1 | Oversized file rejected pre-trust | Implemented | A secret file above the byte limit is rejected before parsing. | |
| req-tap-cares-secrets-size-guard-2 | Limit explicit and overridable | Implemented | The 1 MiB default is a named constant; callers may pass a different bound. | |

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-size-guard-1 | Default Ceiling | Implemented | A secret file larger than 1 MiB is rejected with a `RuntimeSecretError`. | `DEFAULT_SECRET_MAX_BYTES`. |
| req-tap-cares-secrets-size-guard-2 | Per-File Override | Implemented | `metadata.max_bytes` (a positive integer) raises the ceiling for that file; the effective limit is `max(default, declared)`. | Raise-only; enables deliberately large secrets. |
| req-tap-cares-secrets-size-guard-3 | Malformed Override Rejected | Implemented | A `metadata.max_bytes` that is not a positive integer fails envelope parsing. | |
| req-tap-cares-secrets-size-guard-4 | Uniform Across Paths | Implemented | The override is honored on the bulk-load path; the discovery path applies the fixed default before reading each candidate. | |
| req-tap-cares-secrets-size-guard-5 | Hostile-Mount Ceiling Deferred | Proposed | A pre-read absolute ceiling that fails pathological files before any read. | Folds into `req-tap-json-size-guard`. |

## Cross-Scope Access Concern
----
RID: `req-tap-cares-secrets-cross-scope-concern`

Status: `Implemented`

Trace: `narrative` — documents a deliberately deferred control; nothing derives it until the least-privilege work lands

`resolve_secret` is an unguarded lookup today — any code that reaches it can resolve any `scope:key` (the preventive least-privilege control is deferred, [Future Secret Access Control](#future-secret-access-control)). We cannot *prevent* a plugin (arbitrary Python) from resolving a scope it does not own, but we are not powerless: we **observe and alarm**. This is the first instance of the security-posture `CONCERN` discipline (`spec-security-posture.md`, `req-sec-concern-gaps`) — the *detective* half of the same edge whose *preventive* half is the deferred enforcement.

`resolve_secret` emits a `CONCERN` (`spec-tap-logging.md`, `req-tap-logging-concern-signal`; `message_code = CONCERN`, `security`-tagged, `concern_type = cross_scope_secret_access`) when a **plugin** on the call stack resolves a secret outside its own scope.

**Narrow v0 — the zero-false-positive case only.** The tripwire fires solely when a `tap_plugin.<slug>` frame is resolving the install-system scope (`SOURCE_SECRET_SCOPE` = `tap_plugins.source`) — a plugin reaching for the credential that installs its siblings, which has no legitimate case. Broader plugin-resolves-another-plugin's-scope detection carries false positives (a shared-utility plugin) and is a deliberate fast-follow, not shipped in the v0 tripwire, so the concern stream stays clean. Caller identity is best-effort (`tap.caller_identity.calling_plugin_slug`, a stack read a determined plugin can evade); that residual is accepted per `req-sec-honest-risk`. The check is non-blocking (fires open — the resolution proceeds) and is skipped entirely for any non-install scope, so it adds no cost to normal secret resolution.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-cross-scope-concern-1 | Tripwire Fires | Implemented | A plugin frame resolving `SOURCE_SECRET_SCOPE` emits a `security` `CONCERN` (`concern_type = cross_scope_secret_access`). | Highest-signal, zero-false-positive case. |
| req-tap-cares-secrets-cross-scope-concern-2 | Non-Blocking | Implemented | The concern fires open — the resolution proceeds; the check is skipped for any non-install scope. | Detective, not preventive. |
| req-tap-cares-secrets-cross-scope-concern-3 | No False-Positive Fire | Implemented | A non-plugin caller (framework/core/pre-boot installer) resolving the install scope does not fire; nor does a plugin resolving its own scope. | Steady-state clean. |
| req-tap-cares-secrets-cross-scope-concern-4 | Secret-Free Signal | Implemented | The concern names the plugin slug, scope, and key — never secret material. | |
| req-tap-cares-secrets-cross-scope-concern-5 | Preventive Counterpart Named | Implemented | The requirement links its deferred preventive control (`req-tap-cares-secrets-future-access-control`) per the `CONCERN` discipline. | Detection now, prevention later. |

## Instance Identity Across Envelopes
----
RID: `req-tap-cares-secrets-instance`

Status: `Implemented`

Owner ruling IR1–IR7 (2026-12-07; `handoffs/2026-12-07-instance-identity/RULING.md`): an operator names each vendor instance once, as `instance_name` in the secret envelope, and that name is the instance's identity. Several envelopes may name one instance, for example one per account, told apart by their descriptions (IR5 as revised). Core makes sure they describe the same instance, and that a name is not reused for another install.

#### Implementation

- **Declaration.** A component's secret-kind data schema (its `SECRET_KINDS` entry, which already carries `"x-tap-secret": false`) marks top-level properties with `"x-tap-instance"`: `"name"` (the instance's name), `"address"` (where it is reached: host, base_url, gateway; never identity, IR2) or `"invariant"` (a per-instance setting that must not vary, IR3). A kind that marks any field marks exactly one `"name"`. A mark is allowed only on a property the schema marks `"x-tap-secret": false`: these values are compared across envelopes, and a comparison of secrets would tell which envelopes hold the same one. A mark anywhere below the top level, an unknown role, or not exactly one name refuses the component's declaration. Components declaring the same kind must mark it identically, or the later declaration is refused. A kind that marks nothing is not checked. Per-instance settings that live in run configurations today (George, ID2; tap#1860) are not envelope fields, so "invariant" marks are few at first.
- **Agreement.** At run start, after the envelope resolves and validates, the run's envelope and every other loaded envelope of its kind with the same `instance_name` must hold equal `"address"` and `"invariant"` values. Values are compared exactly, as JSON: core does not normalise (a plugin that wants `https://h` and `https://h/` to match stores one form). A disagreement ends the run misconfigured before any batch and before any outbound call. Its summary leads with `instance_conflict`, names both envelopes by `scope:key`, the instance and the fields that "differ as written", and never a value. The check runs for every component kind that resolves an envelope at run start. A readiness probe, `secrets.instance_agreement`, reports every disagreeing pair (envelopes, kind and fields in its context). It isn't critical, since only the runs using those envelopes are refused.
- **The vendor's id: `confirm_instance(vendor_id)`.** On the collector and emitter contexts, beside `confirm_account`, and called before the first batch or send. The instance is the run envelope's kind and `instance_name`. Owner ruling ID6 (a): a vendor install-id change under one `instance_name` is always refused, within a configuration and across configurations. The id is compared with the instance's acknowledged id, when it has one, and with the id recorded by the latest complete run of every configuration naming the instance (this one included), counting only runs that started after the acknowledgement (a run that confirmed the old id and finishes later does not count). Any difference ends the run misconfigured before any batch or send, with a summary leading `instance_id_mismatch` that names what differs and the acknowledge command. A first run (nothing recorded) agrees. The one rule that turns a difference into an outcome is `tap_cares.instance_identity.outcome`.

  Each configuration counts by its latest record, chosen before anything is compared. Another instance name of the kind whose latest run recorded the same id is an `INSTANCE_ID_SHARED` warning on the report: two names may be one install. A collector that catches the mismatch still writes nothing and still ends misconfigured: its context refuses every later GRIFT import, core closes the run on the failure path (so nothing is reconciled by absence), and `confirm_instance` itself is refused once a batch has landed. The confirmed instance is recorded on the job (`instance_kind`, `instance_name`, `instance_id`, indexed on kind and name) and on the run's batch stamps. Plugins make no install-id comparison of their own: core's refusal and the acknowledge command are the one path, so an acknowledgement clears every refusal.
- **Acknowledging a new id.** When an install legitimately changes under its name (a reinstall), an operator acknowledges the new id:

  `manage.py acknowledge_instance_id <secret_kind> <instance_name> --id <new id> --as <username> --reason "<why>"`

  Every argument is required. The operator must hold `cares.configure`, `grid.read` and `grid.write`. The kind must mark an `x-tap-instance` name. The command (service `tap_cares.services.instance_identity.acknowledge_instance_id`) writes the instance's `instance_id_acknowledgement` node, one per kind and name, created by the first acknowledgement and updated by each later one, so the node's history keeps every acknowledgement: the id, the reason, the acknowledging user and when. The write is a labelled grid batch under the operator. From then on, runs of every configuration naming the instance compare against the acknowledged id, and records of runs that started before it no longer count. Any write of the node by any path (the generic service layer, GRIFT, the editor) needs `cares.configure` too: a registered batch check, `tap_cares.instance_acknowledgement`, refuses the batch otherwise, so no grid writer without the capability can move the baseline. This is also the recovery for an instance several configurations share, where no run could otherwise record the new id. Giving the install a new `instance_name` remains correct when it really is a new instance (IR1).
- **The boundary with drift.** Owner ruling ID5 (c): drift is an address or credential-view change only, compared by the plugin against the last-seen values on the instance's node, not against the previous run; it warns and blocks resolution by absence (IR4). The agreement check and any install-id change are misconfiguration, refused before anything is written, and where core's refusal overlaps a plugin's own check, core's refusal wins. `confirm_account` is unchanged: an account is compared within its own configuration, since one instance may hold several accounts.
- **Scope.** `confirm_instance` is on collectors and emitters; actions are out of scope until one needs it. `instance_name` and the address are not secrets (IR7), so they may appear in reports.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-instance-1 | Marks Are Checked At Declaration | Implemented | A kind marking an unknown role, no name or two names, a mark on a field not marked `"x-tap-secret": false`, or a mark below the top level refuses the component's declaration; a kind marking nothing declares fine; two components marking one kind differently refuse the later declaration. | |
| req-tap-cares-secrets-instance-2 | Envelopes Of One Instance Agree | Implemented | A run whose envelope shares its kind and `instance_name` with another loaded envelope that differs in an `"address"` or `"invariant"` field ends misconfigured at start, before any component code runs, with a summary naming `instance_conflict`, both envelopes and the fields, and no value; envelopes of one instance that agree, or that differ only in unmarked fields, run. | |
| req-tap-cares-secrets-instance-3 | The Probe Reports Conflicts | Implemented | The `secrets.instance_agreement` probe is healthy with no conflict, and degraded naming each disagreeing pair's envelopes and fields when there is one. | |
| req-tap-cares-secrets-instance-4 | A Changed Id Is Refused Across Configurations | Implemented | `confirm_instance` with an id that another configuration's latest complete run recorded differently for the same kind and name ends the run misconfigured (`instance_id_mismatch`) before any batch or send, and a collector that catches it can submit no GRIFT that run. | Owner ruling ID6 (a). |
| req-tap-cares-secrets-instance-5 | A Changed Id Is Refused Within A Configuration | Implemented | When the same configuration's latest complete run recorded a different id, `confirm_instance` ends the run misconfigured (`instance_id_mismatch`), and the summary names the acknowledge command; a first run agrees. | Owner ruling ID6 (a). |
| req-tap-cares-secrets-instance-6 | One Id Under Two Names Is Warned | Implemented | When another instance name of the kind last recorded the same id, the run's report carries an `INSTANCE_ID_SHARED` warning naming it. | |
| req-tap-cares-secrets-instance-7 | The Instance Is Recorded | Implemented | A run that confirmed its instance and completed records `instance_kind`, `instance_name` and `instance_id` on its job, and an emitter records them at confirmation. | |
| req-tap-cares-secrets-instance-8 | A New Id Is Acknowledged | Implemented | `manage.py acknowledge_instance_id` by an operator holding `cares.configure` (with `grid.read` and `grid.write`) records the new id on the instance's `instance_id_acknowledgement` node, whose history keeps each acknowledgement; afterwards runs of every configuration naming the instance agree on the new id and refuse the old one. Without the capability, or for a kind that marks no instance name, it is refused and writes nothing. | Owner ruling ID6 (a). |

## Future Secret BaseModel
----
RID: `req-tap-cares-secrets-future-secret-model`

Status: `Backlog`

A future TAP-managed `Secret` or `SecretReference` BaseModel may make secrets grid-accessible without placing secret values on the grid. This model would exercise the dual-existence pattern: an on-grid node for metadata, policy, references, health, usage edges, and schema intent; an off-grid registry/file entry for the actual secret material.

The future model is also a likely place to define or reference a schema for a secret kind. A management command could use that schema and on-grid metadata to generate a starter `<key>.secret.json` file for an operator to fill in outside source control.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-future-secret-model-1 | Backlog Requirement Exists | Backlog | On-grid secret metadata is tracked as a named future requirement. | |
| req-tap-cares-secrets-future-secret-model-2 | Values Stay Off-Grid | Backlog | Any future Secret BaseModel stores references and metadata, not secret values. | |
| req-tap-cares-secrets-future-secret-model-3 | Schema Home Candidate | Backlog | A future Secret BaseModel may define or reference a schema used to generate secret files. | |
| req-tap-cares-secrets-future-secret-model-4 | Generator Command Candidate | Backlog | A future management command may generate starter `<key>.secret.json` files from Secret metadata/schema. | |

## Future Encryption At Rest
----
RID: `req-tap-cares-secrets-future-encryption`

Status: `Backlog`

Encryption at rest for mounted secret files is explicitly deferred. v0 does not define the encrypted file format, key derivation, envelope shape, cipher choice, or reload behavior.

Future encryption work should preserve the v0 runtime contract: after successful decryption, tap-cares receives the same logical secret object shape described in [Secret JSON Shape](#secret-json-shape).

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-future-encryption-1 | Backlog Requirement Exists | Backlog | File encryption is tracked without committing to a format in v0. | |
| req-tap-cares-secrets-future-encryption-2 | Runtime Shape Preserved | Backlog | Future decryption yields the v0 logical secret object shape before registration. | |

## Future Secret Access Control
----
RID: `req-tap-cares-secrets-future-access-control`

Status: `Backlog`

**The honest gap.** `resolve_secret(ref)` is an **unguarded registry lookup** today: any
runtime code that can reach the resolver can resolve *any* `scope:key`. The consumer-first
`scope` convention ([Consumer-First Scoping](#consumer-first-scoping)) *names* an ownership
boundary — and `req-tap-cares-secrets-consumer-scoping-4` even states the intent as "least
privilege: a plugin cannot resolve its siblings' install credential" — but nothing **enforces**
it. `scope` is a namespace label (a `dict` key on `ScopedRegistry`) that buys collision-free
keying and a human/AI-readable owner tag; it is **not** an access-control boundary. So the
least-privilege language in the scoping requirements is, as of v0, **aspirational** — recorded
here per the honest-risk posture (`spec-security-posture.md` `req-sec-honest-risk`) rather than
implied complete.

**What to investigate (someday).** Harden the secret access mechanism so `scope` graduates from
a naming convention into an *enforced* least-privilege boundary — resolution gated on the calling
actor/capability actually owning (or being explicitly granted) the requested `scope`, so a plugin
genuinely cannot resolve another plugin's — or the install system's `tap_plugins.source` —
credentials. Natural design inputs when the work is picked up:

- **The capability system (`tap_auth`).** Gate `resolve_secret` on a capability keyed to the
  scope (e.g. a `secrets.resolve:<scope>` grant, or the caller's bound program-actor owning the
  scope), so the boundary rides the same policy engine as the rest of TAP rather than a parallel
  check. Fits the fine-grained-capabilities direction (read-vs-write, per-owner separability).
- **The future Secret BaseModel** ([Future Secret BaseModel](#future-secret-basemodel)). An
  on-grid Secret/SecretReference node is the obvious home for scope ownership, grant edges, and
  policy metadata — access control and the on-grid model likely land together.
- **Trigger.** Demand-gated like the rest of the secrets backlog: the boundary matters most once
  more than one *mutually-distrusting* consumer (multiple customer plugins, a real multi-tenant
  or partner deployment) shares one instance's mount. Single-operator dev/demo does not exercise
  it. The cheap edges available *now* are (1) keeping the token grammar tight and opaque (no `/`) so a
  scope stays a clean key an enforcement layer can bind to later, and (2) the shipped **detective**
  counterpart — the [Cross-Scope Access Concern](#cross-scope-access-concern) tripwire
  (`req-tap-cares-secrets-cross-scope-concern`) that alarms today where this enforcement will block
  tomorrow. When enforcement lands, the same caller-scope-vs-`ref.scope` comparison flips from log to deny.

This is investigation-not-commitment: it does not fix a cipher, a policy shape, or an enforcement
point. It records that the enforcement is missing and names where it would attach.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-secrets-future-access-control-1 | Backlog Requirement Exists | Backlog | The gap between the named least-privilege intent and the unenforced resolver is tracked as a named future requirement. | Honest-risk: not implied complete. |
| req-tap-cares-secrets-future-access-control-2 | Resolver Authorization | Backlog | Investigate gating `resolve_secret` on the calling actor/capability owning or being granted the requested `scope`. | Reuse `tap_auth`, not a parallel check. |
| req-tap-cares-secrets-future-access-control-3 | Scope As Enforced Boundary | Backlog | Under the hardened mechanism, a consumer cannot resolve a `scope` it does not own — the `consumer-scoping-4` least-privilege claim becomes enforced, not aspirational. | Multi-consumer / multi-tenant trigger. |
| req-tap-cares-secrets-future-access-control-4 | On-Grid Model Alignment | Backlog | Scope ownership / grants likely live on the future Secret BaseModel; access control and that model are expected to co-design. | Links `req-tap-cares-secrets-future-secret-model`. |
