# FIPS Cryptographic Posture

## Overview

This spec is the **center of gravity for FIPS** — the single authoritative place that describes
everything TAP does around FIPS 140-3 and cryptographic-provider provenance. It **owns** the
cross-cutting requirements (the crypto Bill-of-Materials and its gates) and provides an authoritative
**FIPS Requirement Map** that indexes every FIPS requirement in the codebase, including the ones that
keep their structural home in another spec (the base-image build recipe, the OIDC crypto-error rescue,
the plugin manifest declaration). It follows the same "center of gravity + Map" pattern as
[spec-security-posture.md](spec-security-posture.md) and [spec-dev-validation.md](spec-dev-validation.md):
it references leaf surfaces rather than absorbing them, so there is one place to read the whole FIPS
story without duplicating the requirements that naturally live with their subsystem.

The exhaustive decision record — decisions D1–D17 with reversal triggers, lessons L1–L17 (several are
fail-*open* traps), TAP's audited crypto surface, and a re-runnable verification suite F1–F19 where
every positive check is paired with a negative control — is
[doc-fips-assessment-record.md](../docs/misc/doc-fips-assessment-record.md). That doc is the detailed,
measurement-backed artifact; **this spec is the authoritative behavioral contract and the index.**
When they disagree, re-run the verification suite: base images move.

## The two bars (say which one you mean)

"We need FIPS" is ambiguous and the answer changes the architecture. Two very different bars hide under
the word, and every FIPS conversation should name which one:

| Bar | Meaning | TAP's position |
| --- | --- | --- |
| **Use FIPS-validated crypto** | A technical control: crypto operations execute inside a NIST CMVP-validated module, in FIPS mode, approved-algorithms-only. | **FIPS mode on, approved-algorithms-only, provider built from OpenSSL's FIPS code line at a patched version — NOT validated as shipped once the pin moves off a certified version (decision D17, 2026-09-02).** The self-built provider on both containers, default-on; whether the pinned version carries a certificate is DERIVED from `docker/build-openssl-fips.sh` (`tap.fips_pins`), stamped on the SBOM, and guard-checked — never asserted by hand (`req-fips-pin-currency-8`). |
| **Be a FIPS-certified platform** | An audit posture (FedRAMP/DoD): the module's certificate covers *your* Operational Environment and a 3PAO signs off. | **Deferred.** The re-pin path is named: for a build an audit needs the certificate for, pin a version in the `OSSL_CMVP_VALIDATED` table (3.0.9/#4282 or 3.1.2/#4985) via the `bump-openssl-fips` skill and the derived posture flips back to validated. The OE vendor-affirmation question (doc §7.1) then applies as before. |

## The invariant

> **Every cryptographic *provider* that can execute inside the deployed artifact is the system
> OpenSSL FIPS provider at the pinned version — CMVP-validated, or a recorded security-driven build
> of the FIPS code line (D17), and the crypto-BOM says which — or that ecosystem's validated
> equivalent, or is proven unreached, or explicitly named out-of-boundary.**

OpenSSL is merely the provider TAP's *Python* uses. A Go binary, a Rust crate on `ring`/`aws-lc-rs`, a
`libsodium`/`pynacl` wheel, or a JVM's BouncyCastle each carries its OWN crypto that is invisible to
`OPENSSL_CONF` and would silently run non-FIPS crypto with no error. The FIPS posture is therefore not
"grep for MD5" — it is an accounting of every crypto provider present, which is what the crypto Bill-of-
Materials (`req-fips-crypto-bom`) enforces.

## Declare vs. decide (the plugin authority model)

Not every plugin need be FIPS-compatible — a non-FIPS deployment may legitimately use non-FIPS crypto.
But a FIPS-mode system must not silently leak. The authority model that makes this robust separates two
roles, and is the reason a plugin can never exempt itself:

- **The plugin author DECLARES** posture (factual) in the manifest `[fips]` table — VERIFIED against
  the scan, never trusted (`req-tap-plugin-manifest-v0-fips`).
- **The system ENFORCES globally**: in FIPS mode, every assembled plugin must be validated
  (`req-fips-crypto-bom-system-gate`).
- **The operator DECIDES exceptions**: only the deployer waives, per-plugin, in the boot profile, with
  a **mandatory reason**, surfaced and auditable (`req-fips-crypto-bom-waivers`). A plugin cannot excuse
  itself from a deployment's FIPS posture — that would be the leak the whole system closes.

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-fips-crypto-bom | [Crypto Bill-of-Materials](#crypto-bill-of-materials) | Implemented | Enumerate every crypto provider in an artifact (not just OpenSSL); classify each against a curated registry; fail-closed on the unaccounted. `tap.crypto_bom` + `tap.crypto_providers`. |
| req-fips-crypto-bom-ci | [Per-Commit CI Gate](#per-commit-ci-gate) | Implemented | The gate over the installed environment (in CI, `core_ci`: core + the fixture plugins), per-commit. `tap/tests/test_crypto_bom.py`. |
| req-fips-crypto-bom-conformance | [Per-Plugin Conformance](#per-plugin-conformance) | Implemented | Authoring-time report of a plugin's crypto posture + declaration verification. `validate_plugin` `crypto-providers` check. |
| req-fips-crypto-bom-system-gate | [Boot-Time System Gate](#boot-time-system-gate) | Implemented | Global validation at boot under `TAP_FIPS_MODE=1`: core + every plugin, TAP-ABORT on an unwaived non-validated provider. `python -m tap.crypto_bom --gate`. |
| req-fips-single-openssl-core | [One OpenSSL Core Per Process](#one-openssl-core-per-process) | Implemented | Under `TAP_FIPS_MODE=1` the boot self-check refuses to start if more than one libcrypto is loaded in the process, before any crypto runs |
| req-fips-crypto-bom-waivers | [Operator Waivers](#operator-waivers) | Implemented | The justified escape valve: boot-profile `fips_waivers`, deployment-controlled, mandatory reason, surfaced. |
| req-fips-system-gate-opt-out | [The Scan Off, By The Record](#the-scan-off-by-the-record) | Implemented | A deployment outside any authorization boundary may turn the crypto-BOM scan off in its boot record, with a mandatory reason, printed on every start; the environment can only turn it back on; FIPS mode and the self-check stay. |
| req-fips-crypto-bom-waiver-ownership | [Waivers Match Ownership, Not Path Fragments](#waivers-match-ownership-not-path-fragments) | Proposed | A `plugin:` waiver resolves through the installed distribution that OWNS the artifact (RECORD → dist → the plugin whose closure pulled it), never a path-segment string match; a shared dependency has a SET of owners and the match is membership; unmatched waivers are reported; attribution rides every finding. |
| req-fips-crypto-bom-jvm | [JVM-Arrival Tripwire](#jvm-arrival-tripwire) | Implemented | Java is out of scope, but its arrival (runtime/executable/jar/bridge dist) fails the gate loudly — jars are not ELF, so nothing else catches it. |
| req-fips-crypto-bom-source | [Source-Level Scan](#source-level-scan) | Implemented | The Python analog of the ELF fingerprinter: AST-scan TAP + plugin source for pure-Python crypto imports, bare weak-digest usage, and WASM-runtime imports — the crypto the native scan cannot see. |
| req-fips-pin-currency | [Pin Currency](#pin-currency) | Partial | The validated module's pins are re-asserted against upstream, and a bump is transcribed rather than typed. `scripts/verify-openssl-release` built; the schedule is open. |
| req-fips-optout-inventory | [Every FIPS Opt-Out Is Accounted For](#every-fips-opt-out-is-accounted-for) | Implemented | The `default` provider is loaded beside `fips` under `fips=yes`, so only an explicit opt-out reaches it; every opt-out in TAP, plugin and dependency source is a crypto-BOM finding that needs a reviewed reason, and the build proves an ordinary request is still refused. |
| req-fips-pedantic-install | [The Module Is Installed Pedantic](#the-module-is-installed-pedantic) | Implemented | `openssl fipsinstall -pedantic` in both images, so a 3.5-line module enforces its per-check switches; proven by SHA-1 signing being refused in FIPS mode (D18). |

### Crypto Bill-of-Materials
----
RID: `req-fips-crypto-bom`

Status: `Implemented`

`tap.crypto_bom` fingerprints every ELF artifact in a scanned environment for crypto-provider byte
signatures (Go via the build-info magic, Rust `ring`/`aws-lc-rs`, `libsodium`, mbedTLS/wolfSSL/GnuTLS/
NSS/BoringSSL, and a bundled OpenSSL — separate-file or the count check) and classifies each against
the curated registry in `tap.crypto_providers`. Each detected provider resolves to a **disposition**:
`VALIDATED` (routes through the system OpenSSL provider at a CMVP-validated pinned version, directly
or via the system libpq/libcurl), `FIPS_MODE_UNVALIDATED_BUILD` (the same route while the pinned
version carries no certificate — FIPS mode on, approved-algorithms-only, a recorded security-driven
build per D17; a distinct state so presence can never read as a certificate, and not a failure),
`OUT_OF_BOUNDARY` (provisioning/supply-chain crypto, e.g. `uv`'s aws-lc-rs at install time, named-
accepted), `UNREACHED` (present but never executes a security operation, e.g. `gosu`'s dormant Go
crypto/tls), or `MUST_FIX`. A provider with **no disposition** is unclassified and **fails the gate
(fail-closed)** — a new dependency or binary carrying an unknown crypto provider cannot ship until a
human classifies it. Adding a disposition is the reviewable decision (the same discipline as
`tap.guards.surfaces.DECLARED_SURFACES`).

Robustness invariants: Go is disambiguated from a stray `crypto/tls` string by requiring the Go
build-info magic; real paths are resolved so the Wolfi `/bin`→`/usr/bin` and `/lib`→`/usr/lib` symlinks
do not double-count (doc L4); the OpenSSL-version-banner heuristic is deliberately NOT a signal (it is
build metadata, e.g. `git` embeds the system banner); and an anti-fail-open sentinel asserts the scan
actually read binaries and saw the known providers (doc L2/L12).

**Machine-readable form (Proposed).** The findings above are a scan result today. [`req-cicd-sbom-16`](spec-cicd-sbom.md#crypto-bill-of-materials-cbom-in-the-image-sbom) proposes carrying them, with their dispositions, in the attested per-digest CycloneDX document (CycloneDX 1.6+ is the CBOM standard), inside the existing single derivation.

#### Acceptance Criteria

| RID | Name | Status | Detail | Notes |
| --- | --- | :---: | --- | --- |
| req-fips-crypto-bom-1 | Provider enumeration | Implemented | Fingerprints native artifacts for non-OpenSSL provider signatures + the bundled-OpenSSL classes; `openssl-system` (incl. via libpq/libcurl) takes the boundary DERIVED from the pin — VALIDATED or FIPS_MODE_UNVALIDATED_BUILD — and is unclassified (fails) when the pin is unreadable. | `tap.crypto_providers.system_openssl_boundary()` classifies against the RUNNING provider version (the active `fips` provider when observable, the pin otherwise) looked up in the CMVP table; `tap.crypto_bom.shipped_provider_finding` records a pin/active mismatch (code newer than its image, or the reverse) visibly without refusing — the running provider is the FIPS fact, and the lean-boot gate runs every branch against the published image by design. |
| req-fips-crypto-bom-2 | Curated dispositions, fail-closed | Implemented | Every detected provider needs a disposition (VALIDATED / FIPS_MODE_UNVALIDATED_BUILD / out-of-boundary / unreached / must-fix); an undispositioned one fails. | The reviewable decision; `tap.crypto_providers`. |
| req-fips-crypto-bom-3 | Reusable scope | Implemented | `scan()` takes explicit roots — the same call scans core's environment or a single plugin's isolated closure. | Enables the per-plugin conformance surface. |

### Per-Commit CI Gate
----
RID: `req-fips-crypto-bom-ci`

Status: `Implemented`

`tap/tests/test_crypto_bom.py` runs `core_report()` over the installed environment and asserts no
unclassified or non-validated provider over whatever this stack installed — in CI, `core_ci` (core + the
fixture plugins). Until tap#638 retired it, the plugin union also ran this scan over every plugin at
once; a plugin that leaks a non-FIPS provider is now caught by its own conformance check in its own
repository's CI and nightly ([Per-Plugin Conformance](#per-plugin-conformance)) — making core
FIPS-capable is worthless if a plugin ships `pynacl` or a Go collector. The gate also asserts it actually read binaries
and saw the known providers, so an empty scan fails loudly instead of a false all-clear.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-fips-crypto-bom-ci-1 | Core CI asserts a clean environment | Implemented | `tap/tests/test_crypto_bom.py` runs `core_report()` over the installed environment; an unclassified or non-validated provider fails. | |
| req-fips-crypto-bom-ci-2 | Empty scan fails loudly | Implemented | The CI assertion requires that binaries were actually read and the known providers were seen — an empty scan is a failure, never a false all-clear. | |

### Per-Plugin Conformance
----
RID: `req-fips-crypto-bom-conformance`

Status: `Implemented`

The `validate_plugin` `crypto-providers` check (`tap.crypto_bom.scan_plugin`) scans a plugin's shipped
native artifacts + declared dependencies and reports its crypto posture, and VERIFIES the manifest
`[fips]` declaration (`req-tap-plugin-manifest-v0-fips`) against the scan: a false `compatible` FAILS, an
honest `uses-nonvalidated` PASSES, an undeclared leak WARNs. A warning by default (a plugin may
legitimately use non-FIPS crypto in a non-FIPS deployment); `--strict` conformance CI escalates it.

**One verdict, not two (tap#377, 2026-09-10).** An honest declaration is not a boot. zizmor declared
`uses-nonvalidated` with its providers, passed conformance, and its own `ci` stack TAP-ABORTed at the
system gate because nothing had checked that the record WAIVED what the manifest declared — a green
conformance the boot gate then contradicts is worse than none. So conformance now DERIVES the boot
gate's verdict for the plugin's own `ci` record (the published image is FIPS default-ON) from the same
scan, the same classifier and the same waiver matching (`tap.crypto_bom.ci_record_verdict`, over
`apply_waivers`): every non-validated provider — found by the scan, or declared in `[fips] providers`
when its artifact is not on disk at authoring time — must be waived on
`tap_plugin/<slug>/boot/ci.boot.json` or the check warns "will TAP-ABORT" (red under `--strict`). The
scan reaches a dependency's binaries where they are installed (`installed_distribution_roots`: console
scripts, native extensions); a declared distribution it cannot read is named *unobservable*, never
clean. The posture — found / waived / declared-unwaived / unobservable / verdict — is the check's
`details` and one `fips-posture:` line the reusable CI's conformance summary reads.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-fips-crypto-bom-conformance-1 | Scan verifies the declaration | Implemented | `scan_plugin` checks shipped native artifacts + declared dependencies against the manifest `[fips]` declaration; a false `compatible` FAILS. | Declare-vs-decide, verified. |
| req-fips-crypto-bom-conformance-2 | Honest non-validated passes | Implemented | A plugin declaring `uses-nonvalidated` passes the check. | Honesty is not punished. |
| req-fips-crypto-bom-conformance-3 | Undeclared leak warns, strict escalates | Implemented | An undeclared provider WARNs by default; `--strict` promotes the warning to a failure. | |
| req-fips-crypto-bom-conformance-4 | One verdict: the ci record's boot outcome is derived here | Implemented | `ci_record_verdict` applies the boot gate's classifier and `fips_waivers` matching to the plugin's own `ci` record; a non-validated provider that is neither validated nor waived — found, or declared with no observable artifact — WARNs "will TAP-ABORT" and fails `--strict`; a malformed waiver fails outright. | `tap/tests/test_crypto_bom.py::test_ci_record_verdict_*`, `tap_plugins/tests/test_validate_crypto.py::test_undeclared_native_binary_makes_the_ci_stack_abort`, `::test_declared_provider_needs_a_ci_record_waiver`, `::test_declared_provider_waived_on_the_ci_record_boots`, `::test_malformed_waiver_on_the_ci_record_fails`. |
| req-fips-crypto-bom-conformance-5 | A dependency's binaries are scanned; the unreachable are named | Implemented | `installed_distribution_roots` adds the installed files of the plugin's declared distributions (console scripts, native extensions) to the scan; a distribution not installed where the scan runs is reported *unobservable at authoring time*, never clean. | `tap/tests/test_crypto_bom.py::test_installed_distribution_roots_reads_installed_files_and_names_the_rest`, `::test_scan_plugin_fingerprints_a_dependency_binary_outside_the_plugin_tree`, `tap_plugins/tests/test_validate_crypto.py::test_uninstalled_dependency_is_named_unobservable_not_clean`. |
| req-fips-crypto-bom-conformance-6 | Posture is legible in the lane | Implemented | The check emits its posture (found / waived / declared-unwaived / unobservable / `ci_verdict`) as `details` and as one `fips-posture:` line; `plugin-ci.yml`'s conformance summary renders it as a row. | `.github/workflows/plugin-ci.yml` conformance Summary step. |

### Boot-Time System Gate
----
RID: `req-fips-crypto-bom-system-gate`

Status: `Implemented`

`python -m tap.crypto_bom --gate`, wired into `docker/entrypoint.sh` after the `tap.fips` self-check.
When `TAP_FIPS_MODE=1` it scans the whole assembled environment — core + every installed plugin — and
emits `TAP-ABORT`, refusing to serve, if any crypto provider is non-validated, unless an operator waiver
excuses it. No-op when FIPS is off (a non-FIPS deployment may use non-FIPS crypto). This is the "global
validation" half of declare-vs-decide: `tap.fips` proves the OpenSSL-backed Python layer is enforced,
but it is blind to a plugin's own non-OpenSSL crypto — this gate is what sees it.

**Proposed, not built:** for a deployed product image, the static scan may run at build time, with its
verdict a detached attestation on the finished image. Start may accept that verdict instead of
rescanning **only** under every condition
[`req-tap-bake-crypto-bom`](spec-tap-baked-instance.md#the-crypto-verdict-travels-with-the-image) lists.
That requirement is the one place the conditions are stated, so this paragraph does not restate them.
Anything short of all of them runs the full gate as described above. The `tap.fips` self-check still
runs on every start, and the refusal rule is unchanged.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-fips-crypto-bom-system-gate-1 | Gate wired after the self-check | Implemented | `python -m tap.crypto_bom --gate` runs in `docker/entrypoint.sh` after the `tap.fips` self-check. | |
| req-fips-crypto-bom-system-gate-2 | FIPS-on refuses on non-validated | Implemented | With `TAP_FIPS_MODE=1`, any non-validated provider without an operator waiver emits `TAP-ABORT` and the instance refuses to serve. | |
| req-fips-crypto-bom-system-gate-3 | FIPS-off is a no-op | Implemented | With FIPS mode off the gate does nothing — a non-FIPS deployment may use non-FIPS crypto. | |

### One OpenSSL Core Per Process
----
RID: `req-fips-single-openssl-core`

Status: `Implemented`

Two libcrypto builds loaded into one process both read the FIPS config and both load the one
`fips.so`, whose static state a second loader cannot use (openssl/openssl#27691). Nothing fails at
load time; the damage surfaces later and somewhere else. In tap#933 the first symptom was
`rand_new_drbg: unable to fetch drbg` inside an EC keygen, after a CI uv cache served a
`cryptography` wheel compiled against OpenSSL 3.6 into an image whose CPython uses OpenSSL 4.0.
The same collision has other roads: a dependency that bundles its own OpenSSL (assessment record
L17), and libpq linked to a different OpenSSL than Python (tap#933's libpq-18).

So `tap.fips` checks the outcome rather than any one cause. Under `TAP_FIPS_MODE=1`, before any
crypto runs, it imports every library that does crypto in the process (`_hashlib`,
`cryptography`'s bindings, `psycopg`; importing maps them without exercising them), reads
`/proc/self/maps`, and emits `TAP-ABORT` naming every libcrypto path if there is more than one. A path counts by its file name: the system's `libcrypto.so.N` and the hashed `libcrypto-<hash>.so.N` a wheel bundles its own copy under (auditwheel's convention) are both cores. An unreadable maps file is a refusal too, never a pass.

**What it cannot see.** A core linked *statically* into an extension maps as that extension, not as a libcrypto file, so this check is blind to it by construction. TAP builds `cryptography` and `psycopg` from source against the system OpenSSL (assessment record D7/L9); a `cryptography` carrying its own non-FIPS copy would still compute MD5, which the self-check's negative control refuses; and other native crypto is `req-fips-crypto-bom-system-gate`'s job, by ELF fingerprint. Whether that gate distinguishes a second, static OpenSSL inside one extension from the system library is not established here.
It runs first because, in the two-core case, the first positive control is exactly what dies, with
an error that points nowhere near the cause.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-fips-single-openssl-core-1 | Two cores refuse to boot | Implemented | With two distinct libcrypto paths mapped, the self-check raises naming both, and the entrypoint emits `TAP-ABORT`. | `tap/tests/test_fips.py` |
| req-fips-single-openssl-core-2 | Checked before any crypto | Implemented | The check runs before the first positive control; with two cores, no crypto operation is attempted. | |
| req-fips-single-openssl-core-4 | Bundled copies and unreadable maps refuse | Implemented | A `libcrypto-<hash>.so.N` bundled by a wheel counts as a core; an unreadable `/proc/self/maps` raises rather than passing. | Review of tap#977 |
| req-fips-single-openssl-core-3 | One library, one core | Implemented | Several mapped segments of one library count as one core, so a healthy process passes. | Live check: one core in all five running dev stacks, 2026-10-06 |

### Operator Waivers
----
RID: `req-fips-crypto-bom-waivers`

Status: `Implemented`

The deployment-side escape valve. The boot profile's `fips_waivers` array (schema in
`tap_boot/schemas/boot.schema.json`) names, per entry, a plugin/artifact + provider being excused and a
**mandatory `reason`** — a blank reason is rejected (you cannot waive silently). A waived finding stops
being a failure but is **recorded as WAIVED with its reason**, so every FIPS exception is auditable
rather than hidden. Waivers live in the boot profile (operator-controlled), never in the plugin's own
manifest: authority to waive a system security property rests with the deployer, not the code author.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-fips-crypto-bom-waivers-1 | Waiver names target and reason | Implemented | Each `fips_waivers` entry names the plugin/artifact + provider being excused and carries a mandatory `reason`; a blank reason is rejected. | You cannot waive silently. |
| req-fips-crypto-bom-waivers-2 | Waived findings stay auditable | Implemented | A waived finding stops failing but is recorded as WAIVED with its reason. | Exception, not erasure. |
| req-fips-crypto-bom-waivers-3 | Operator-only authority | Implemented | Waivers live in the boot profile; a plugin's own manifest cannot waive. | The deployer holds the authority. |

### The Scan Off, By The Record
----
RID: `req-fips-system-gate-opt-out`

Status: `Implemented`

The crypto-BOM system gate reads every ELF file and parses every source file of the assembled
environment, so it is the longest step of a start that installs nothing: 12 s on a warm host and 49 s
on a Codespace resumed from a prebuild, measured 2026-11-23. Inside an authorization boundary that
scan is the evidence that no unvalidated crypto ships. Outside one, in a visitor's own Codespace or on
a laptop, nobody relies on it. Ruled by George, 2026-11-24: there it may be dropped, and FIPS kept.

The decision is the deployer's, and it is made where waivers are made, under the same rule: the boot
profile's `fips_system_gate` object, `{"mode": "off", "reason": "…"}`, with a mandatory non-blank
reason. With nothing declared, or `mode` `on`, the scan runs. Off, the gate prints
`crypto-BOM scan OFF by boot profile '<id>' (fips_system_gate): <reason>` on every start and scans
nothing. A deployment inside a boundary that reuses an image whose record says off sets
`TAP_FIPS_SYSTEM_GATE=required`, and the scan runs. Any other value of that variable refuses the
boot, so nothing in the environment can turn the scan off, and a typo is never read as off.

Nothing can tell a deployment outside a boundary from one inside, so the setting is an
authority, not a check: whoever chooses the boot record decides, as with waivers. Two things bound it.
tap's own profiles never set it, so CI's and development's scans keep running. And a deployment
inside a boundary that reuses someone else's image sets `TAP_FIPS_SYSTEM_GATE=required`.

FIPS mode, the FIPS provider and the `tap.fips` self-check are not part of this setting: they run as
they always do. An image that is not in FIPS mode skips the scan already (`req-fips-crypto-bom-system-gate`).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-fips-system-gate-opt-out-1 | Off Only With A Reason | Implemented | `fips_system_gate` absent or `on` runs the scan; `off` skips it only with a non-blank reason; a blank or missing reason, or an unknown mode, refuses the boot. | The schema says the same; the gate re-checks it, since it reads the record directly |
| req-fips-system-gate-opt-out-2 | The Environment Only Tightens | Implemented | `TAP_FIPS_SYSTEM_GATE=required` runs the scan whatever the record says; any other non-empty value refuses the boot. | |
| req-fips-system-gate-opt-out-3 | Skipped Out Loud | Implemented | A skipped scan prints the profile and the reason, scans nothing and exits 0; a malformed setting prints a TAP-ABORT and exits 1. | |
| req-fips-system-gate-opt-out-4 | Not In tap's Own Profiles | Implemented | No boot profile shipped in tap (`boot/*.boot.json`) sets `fips_system_gate` `off`: those profiles are where the scan's evidence comes from, in CI and in development. A product sets it in its own record, in its own repository. | Raised by both review seats on tap#1350: nothing can tell a deployment outside a boundary from one inside, so the guard keeps tap's own evidence whole and leaves the choice to the deployer |

### Waivers Match Ownership, Not Path Fragments
----
RID: `req-fips-crypto-bom-waiver-ownership`

Status: `Proposed`

Today `_waiver_matches` (`tap/crypto_bom.py`) honours a `plugin: <slug>` waiver when the slug is an
fnmatch of the finding's artifact path **or appears as any path segment of it** — the assumption being
that a plugin owns files under a directory named for it. That assumption is false for the case that
first exercised waivers (2026-09-02, zizmor-tap#1): the non-validated provider lived in a *dependency's*
console script, `/app/.venv/bin/zizmor`, which matched only because the binary happens to share the
plugin's name. The string match fails in both directions:

- **Under-match, loud.** A plugin whose Tier-0 dependency ships a binary under a different name
  (`plugin: sbom_tool` waiving `/app/.venv/bin/syft`) never matches; the boot refuses to serve
  until the operator discovers the `artifact` glob form. Annoying, safe.
- **Over-match, silent.** A slug equal to an unrelated path segment excuses an artifact the
  operator never reviewed, and a waiver written for one plugin can excuse a provider another
  plugin pulled in under a coincident name. A waiver is a security exception; an exception that
  applies wider than it was written is the presence-is-not-correctness failure with a FIPS badge on
  it.

This requirement replaces the guess with a derivation. The scanner already reads installed
distributions (`importlib.metadata`), and every distribution's `RECORD` lists the files it installed,
including console scripts under `bin/`. Under this requirement the **owner** of an artifact is the
distribution whose RECORD names it, and the **plugins** that own a distribution are those whose
install closure pulled it — a plugin's own dist, or a dist reachable through `Requires-Dist` from it.
The pre-boot install stage has the boot record's install set (`install.plugins[]`); it does not derive
dependency ownership today, and doing so is part of this requirement. Ownership then becomes one
derivation the report carries and the matcher consults; the operator's `plugin:` names a plugin, not
a substring.

#### Implementation

- Attribute every finding at scan time: `artifact` (path) plus `owner_dist` (from RECORD) plus
  `owner_plugins` — the SET of slugs whose closures contain that dist (a shared dependency has
  several owners; `core` for the harness venv; `unowned` when no RECORD claims the file — reported,
  never silently core).
- **A waiver is keyed per plugin per library** (ruled 2026-09-03): `plugin: <slug>` is mandatory and
  names the plugin whose USE of the library the reason describes, and exactly one selector narrows
  the library — `dist: <name>` (exact, PEP 503-normalized `owner_dist`) or `artifact: <glob>` (the
  explicit, reviewable override for the rare file no RECORD claims). There is no plugin-less form:
  the schema's former `plugin: dist:<name>` spelling is retired, because a waiver written against a
  distribution alone excuses every plugin that pulls it with a reason that was only ever true of
  one. `core` is a plugin slug like any other — the harness venv — so a core waiver never covers a
  plugin's use, and a plugin's waiver never covers core's. A waiver matches a finding iff
  `slug ∈ owner_plugins` AND the selector matches (`owner_dist == name`, or the artifact glob).
- **Shared owners are a conjunction, never an any-match.** A reason is a claim about how ONE plugin
  uses the artifact ("zizmor never opens the network"); it says nothing about another plugin
  calling the same wheel online. So for a non-validated provider with several `owner_plugins`, the
  gate serves only when EVERY owner holds its own waiver for that library, each with its own
  reason. One unwaived owner is a finding *for that owner*, named as such in the gate output —
  never "waived" because a sibling was. The WAIVED entry lists each owner beside the reason that
  covered it, so an auditor reads per-plugin justifications rather than one sentence stretched
  over two plugins.
- **A waiver that matches no finding is reported** ("stale waiver: excuses nothing") in the gate
  output and the boot record. A waiver nobody needs is either a leftover from a removed dependency
  or a mistyped target; both should be visible, because a stale waiver reads as protection.
- The boot record's WAIVED entries carry `owner_dist` and `owner_plugins`, so an auditor sees *what*
  was excused, not only *that* something was.
- `validate_plugin`'s authoring-time scan gains the same attribution when it learns to resolve a
  declared dependency's wheel (tap#302 finding: today it does not reach dependencies at all).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-fips-crypto-bom-waiver-ownership-1 | Owner Derived From RECORD | Proposed | For a console script installed by a dependency wheel (the zizmor binary is the fixture), the finding's `owner_dist` is that wheel's distribution and `owner_plugins` contains every plugin whose closure pulled it. | Derive once; no path heuristics. |
| req-fips-crypto-bom-waiver-ownership-2 | Slug Matches Owner Only | Proposed | A `plugin: <slug>` waiver excuses a finding iff `slug ∈ owner_plugins`; a slug that is merely a path segment of some other plugin's artifact excuses nothing. | The over-match is closed. |
| req-fips-crypto-bom-waiver-ownership-3 | Renamed Binary Still Waivable | Proposed | A dependency binary whose name differs from the plugin slug is excused by the plugin's slug waiver, without an `artifact` glob. | The under-match is closed. |
| req-fips-crypto-bom-waiver-ownership-4 | Stale Waiver Reported | Proposed | A waiver matching no finding is reported by the gate and recorded in the boot record; it never fails the boot on its own. | A waiver nobody needs is visible. |
| req-fips-crypto-bom-waiver-ownership-5 | Attribution Surfaced | Proposed | Every finding and every WAIVED entry in the boot record carries `owner_dist` and `owner_plugins`; `unowned` is a distinct value, never folded into `core`. | Three states, never two. |
| req-fips-crypto-bom-waiver-ownership-6 | Shared Owners Waive Separately | Proposed | For an artifact with two owning plugins and a waiver from only one, the gate refuses with a finding naming the unwaived owner; with a waiver from each (each carrying its own reason), it serves and the WAIVED entry lists each owner beside the reason that covered it. | Conjunction, not any-match. A reason for one plugin's use is never applied to another's. |
| req-fips-crypto-bom-waiver-ownership-7 | Dist Selector Is Exact And Plugin-Scoped | Proposed | `plugin: <slug>` + `dist: <name>` excuses a finding iff `slug ∈ owner_plugins` and `owner_dist` is that distribution (normalized); a distribution whose name is merely a path fragment of another's artifact excuses nothing, and a `dist:` without a `plugin:` is a schema error. | The plugin-less form is retired. |
| req-fips-crypto-bom-waiver-ownership-8 | Core Is A Slug | Proposed | A waiver with `plugin: core` excuses only findings whose `owner_plugins` contains `core`; it never covers a plugin's use of the same library, and a plugin's waiver never covers core's. | The harness venv is one owner among several. |

### JVM-Arrival Tripwire
----
RID: `req-fips-crypto-bom-jvm`

Status: `Implemented`

Java/BouncyCastle is out of the current scope (Python + subprocess Go tools + Rust extensions), but its
arrival must not be silent: jars/classes/`libjvm.so` are not ELF, so the fingerprinter is blind to JVM
crypto (JCA providers / BouncyCastle → BC-FIPS). The gate fails-closed the moment a JVM runtime,
executable, `.jar`/`.class` artifact, or bridge distribution (`jpype`/`pyjnius`/`jep`/`py4j`) appears —
the loud "now build the Java crypto layer" signal, rather than shipping a silent non-FIPS JVM.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-fips-crypto-bom-jvm-1 | JVM artifacts fail closed | Implemented | A JVM runtime, executable, or `.jar`/`.class` artifact in the scanned environment fails the gate. | The fingerprinter is ELF-blind to JVM crypto. |
| req-fips-crypto-bom-jvm-2 | Bridge distributions fail closed | Implemented | An installed `jpype`/`pyjnius`/`jep`/`py4j` distribution fails the gate. | The loud build-the-Java-layer signal. |

### Source-Level Scan
----
RID: `req-fips-crypto-bom-source`

Status: `Implemented`

The ELF fingerprinter sees *native* crypto and the dist-name check sees *known installed packages*.
Neither sees crypto that is **pure-Python** (no native extension to fingerprint) or a weak primitive
*used* in our own source. `tap.crypto_bom.scan_source` closes that gap — the Python analog of the ELF
signatures, run over TAP core + installed plugin source as part of `core_report` and `scan_plugin`:

1. **Non-validated crypto imports** — an AST walk flags `import ecdsa`/`rsa`/`nacl`/`Crypto`/`jose`/
   `passlib`/… (pure-Python or non-OpenSSL crypto). `hashlib`/`hmac`/`secrets`/`ssl`/`cryptography`/
   `psycopg` are *not* flagged — they route through the system OpenSSL. Undispositioned → fails.
2. **Bare weak-digest usage** — `hashlib.md5(…)` / `hashlib.new("md5", …)` / a bare `md5(…)` for a
   *security* use (no `usedforsecurity=False`) is a latent bomb (it raises under FIPS only when the
   path executes); flagged at build time — automating the assessment record's F13. SHA-1 is approved
   as a hash and is not flagged.
3. **WASM-runtime tripwire** — WebAssembly crypto cannot execute without a host runtime, and in Python
   that runtime is a package (`wasmtime`/`wasmer`/`pywasm`). Detecting the runtime (import or installed
   dist) is the tripwire, exactly like the JVM's `libjvm.so` — the opaque `.wasm` module itself is not
   parsed (it is frequently stripped; the runtime is the honest, cheap entry-point catch).

AST (not grep) so a string literal like `"md5"` in a data table is never mistaken for a call. Test code
and `tap.fips` itself are skipped — they legitimately execute MD5 as negative controls. The expanded
`KNOWN_NONFIPS_DISTRIBUTIONS` denylist (ecdsa, rsa, python-jose, passlib, …) catches the same pure-Python
crypto at the *installed-package* layer too, so a transitive pull is caught by name even when never
directly imported. **Residuals (named):** a *novel* crypto module name absent from the registry, and
crypto inside a third-party dependency's own source (not TAP/plugin source), remain the same
fail-open-on-the-unknown edge the ELF signatures have.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-fips-crypto-bom-source-1 | Non-validated imports flagged | Implemented | The AST walk flags pure-Python / non-OpenSSL crypto imports; an undispositioned finding fails. OpenSSL-routed modules (`hashlib`, `hmac`, `secrets`, `ssl`, `cryptography`, `psycopg`) are not flagged. | |
| req-fips-crypto-bom-source-2 | Weak-digest security use flagged | Implemented | A bare MD5 construction for a security use (no `usedforsecurity=False`) is flagged at build time; SHA-1 as a hash is approved and not flagged. | Automates the assessment record's F13. |
| req-fips-crypto-bom-source-3 | WASM runtime tripwire | Implemented | An imported or installed WASM host runtime (`wasmtime`/`wasmer`/`pywasm`) fails closed. | The `libjvm.so` pattern for WASM. |

### Every FIPS Opt-Out Is Accounted For
----
RID: `req-fips-optout-inventory`

Status: `Implemented`

Both images load three providers: `fips` (the validated module), `base` (key encoders and decoders, no crypto) and OpenSSL's `default`, under `default_properties = fips=yes` (decision D21, `docs/misc/doc-fips-assessment-record.md`). That property is merged into every fetch in the process, and nothing in `default` satisfies it except key encoders and decoders, so an ordinary request is served by the FIPS module and nothing else. This is the layout OpenSSL documents in `fips_module(7)`, "Loading the FIPS module at the same time as other providers".

`default` answers only a request that explicitly steps outside `fips=yes`: Python's `usedforsecurity=False`, or a `-fips`, `fips=no` or `provider=default` property query. FIPS 140-3 permits a non-approved algorithm for a use that is not a security function (IG 2.4.A), and that is what these are meant for: Django shortens long index names with MD5 on every boot. But once `default` is loaded, an opt-out can reach any algorithm OpenSSL implements, not only MD5. So the posture holds only if no opt-out serves a security function, and that is checked, not assumed.

The crypto-BOM inventories every opt-out in TAP's source and in the installed source of TAP's own locked dependency closure (-6). Each one must match a reviewed entry in `tap.crypto_providers.FIPS_OPT_OUTS`, naming a file, the function that encloses the opt-out (never a line number, and never a whole file), how many opt-outs that function was reviewed with and a digest of the code that was reviewed, plus the reason the algorithm it reaches protects nothing (`non-security-use`), or the reason it is never reached (`unreached`). An opt-out with no entry is unclassified and fails the boot-time gate, so a dependency upgrade that adds one, in another function of an already-reviewed file or inside an already-reviewed function, stops the boot until someone reviews it. So does an upgrade that edits a reviewed function without adding an opt-out, because what the opt-out computes can change with the code around it.

An opt-out that does serve a security function cannot be recorded as non-security. `requests`' HTTP Digest auth hashes credentials with MD5 and SHA-1 under `usedforsecurity=False`. It is recorded as unreached, and any use of `HTTPDigestAuth` in TAP or plugin source is a must-fix finding.

Chainguard's own route to non-security MD5 is different. Their "Legacy Allowed" provider tags MD4, MD5, SHA-1, SHA-224 and AES-ECB `fips=yes`, so a plain MD5 request succeeds with no declaration at all (verified 2026-11-25, tap#1390). That would defeat `tap.fips`'s negative control, so both images keep it off.

The inventory reads Python source only. Native code is out of reach. The ELF layer covers bundled crypto, and the system libraries TAP loads (libpq, krb5, `cryptography`'s extension) pass no property query of their own.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-fips-optout-inventory-1 | Every opt-out is a finding | Implemented | A `usedforsecurity=` argument that is anything but a literal `True` (`False`, `0`, a variable), the `"usedforsecurity"` key spelled as a string (a `**{...}` call), and a string constant that is an OpenSSL property query stepping outside `fips=yes`, in TAP source or in an installed dependency TAP itself locks (-6), is a crypto-BOM finding. Each clause is parsed, not matched against known spellings: any `fips` clause that does not affirm `yes` (`-fips`, `fips=no`, `fips!=yes`, `?fips=no`) and any `provider` clause naming something other than `fips` or `base`. TAP's own test suite and `tap.fips` are skipped (-5). | `tap.crypto_bom._optout_findings`; a byte prefilter keeps the scan under a second. |
| req-fips-optout-inventory-2 | Each needs a reviewed reason | Implemented | An opt-out matches a `FIPS_OPT_OUTS` entry recorded `non-security-use` or `unreached`, with a reason, or it is unclassified and fails the gate. Using a name whose opt-out serves a security function (`HTTPDigestAuth`) is must-fix. | A file, its function and a reviewed count, never a line number or a whole file. One more opt-out than reviewed fails the scope. |
| req-fips-optout-inventory-3 | `default` stays behind `fips=yes` | Implemented | Both images activate `default` beside `fips` and `base` with `default_properties = fips=yes`, keep Chainguard's legacy provider off, and fail the build unless a plain MD5 and a plain ChaCha20 request are refused and an explicit non-security MD5 request is served. In a FIPS-mode process, plain `hashlib.md5()` is refused and `md5(usedforsecurity=False)` works. | `docker/activate-fips-system-wide.sh`; the rollback activation in both Dockerfiles loads `default` too. |
| req-fips-optout-inventory-4 | A review is bound to the code it read | Implemented | Each `FIPS_OPT_OUTS` entry records `tap.spec_trace.full_code_hash_of`, the full SHA-256 of the reviewed unit's positions-stripped AST, where the unit is the outermost function enclosing the opt-out, else its class, else its module. A unit whose digest differs is unclassified and fails the gate, naming both digests, even when no opt-out was added. Formatting, comments and docstrings do not change the digest. | A dependency bump that leaves a reviewed function alone passes; one that edits it is a new review. Full length because the threat is a deliberate collision search, which 48 bits does not resist. Ruled Q41a and Q47, 2026-11-28. |
| req-fips-optout-inventory-5 | Only TAP's own tests are exempt | Implemented | Test code (a `test_*.py` file or a `tests/` package) is skipped only under TAP's own source roots. An installed dependency's test code is inventoried like the rest of it, because it is installed beside that code and importable. | `tap.crypto_bom._optout_findings(own_test_roots=)`; `core_report` passes the core roots. Ruled Q41b, 2026-11-28. |
| req-fips-optout-inventory-6 | Core inventories only what core locks | Implemented | The boot gate inventories opt-outs in TAP's source and in the installed distributions of TAP's own locked closure: `uv.lock`'s `tap` package, its dependency groups and the extras they request, closed transitively. A plugin's source and a distribution only a plugin pulls in are not inventoried, and `scan_plugin` inventories none; core records nothing about a plugin. A plugin will carry its own reviewed exemptions in its own repository (tap#1413). Without a readable lock the gate inventories every installed distribution. | `tap.crypto_bom.core_locked_closure`, `_core_dependency_source_roots`. Ruled 2026-11-29 (Q96): aws_core's botocore opt-outs are the case. A FIPS-mode boot with a plugin installed is unreviewed for that plugin's opt-outs until tap#1413. |

### The Module Is Installed Pedantic
----
RID: `req-fips-pedantic-install`

Status: `Implemented`

From the 3.5 line on, the FIPS module honours the per-check switches that `openssl fipsinstall` writes into `fipsmodule.cnf`: security checks, EMS, DRBG digest truncation, key and digest minimums and the rest. The 3.0 module ignored them. A plain `fipsinstall` writes every switch as `0`. Measured on the 3.5.8 spike images, that made the module looser than the 3.0.22 module it replaced: ECDSA P-256 and RSA-2048 signing with SHA-1 were refused by 3.0.22 and allowed by 3.5.8. `-pedantic` sets the switches, and SHA-1 signing, 1-byte HMAC keys, RSA PKCS#1 v1.5 encryption and TDES encryption are refused. The full `core_ci` lane passed under it with identical counts (decision D18, `docs/misc/doc-fips-assessment-record.md`).

The switches are not complete coverage. Observed under `-pedantic` on 3.5.8: `hmac.new` with a short key is allowed, `hashlib.pbkdf2_hmac` is not lower-bound checked, and a TLS 1.2 handshake without EMS still succeeds. Those gaps are named in D18 and tracked in epic #1003, never assumed closed.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-fips-pedantic-install-1 | Installed Pedantic | Implemented | Both images' `openssl fipsinstall` lines carry `-pedantic`. | `tap/tests/test_fips_pedantic.py` reads both Dockerfiles. |
| req-fips-pedantic-install-2 | SHA-1 Signing Refused | Implemented | In a FIPS-mode process, an RSA-2048 PKCS#1 signature over SHA-256 succeeds and the same signature over SHA-1 is refused. | Probed in a fresh subprocess, because a refused fetch poisons the process's library context (L18). Not ECDSA: through `cryptography` an ECDSA SHA-1 signature succeeds even on 3.0.22, most likely because the module receives a precomputed digest, so that probe would prove nothing. |

### Pin Currency
----
RID: `req-fips-pin-currency`

Status: `Partial`

`req-cicd-supply-chain-provenance-3` proves the source we compile is the source OpenSSL published.
It says nothing about whether the thing we pinned is still the thing we should pin. Those pins —
`OSSL_VERSION`, `OSSL_SHA256`, `OSSL_SIGNING_PRIMARY` in `docker/build-openssl-fips.sh`, plus the
committed key — are transcribed by a human, reviewed once, and were then not looked at again for
three days.

**The tension this requirement exists inside.** A CMVP-validated module is *frozen at the validated
version, by construction* — certification is of a specific build, so "validated" and "currently
patched" are mutually exclusive properties of the same artifact. FIPS therefore **adds** patch-lag
risk rather than removing it. The goal cannot be to close that gap; it is to **bound it and see it**:
know promptly when the frozen module is affected, and have a pre-decided path to move.

**The operator ruling that governs the move (2026-08-31, read literally on 2026-09-02 — decision
D17 in the assessment record):** *a secure OpenSSL matters more than a FIPS-validated one.* Patching
a serious flaw is the **expected** outcome, not merely a permitted one, and validated-module status is
what yields. "We shipped a known-vulnerable crypto provider because moving would have cost us the
certificate" is not a position this project takes. D17 applies this to the pin itself: it tracks the
FIPS code line's patched releases, the shipped artifact honestly declares "not validated as shipped"
when the version has no certificate (a distinct crypto-BOM state, `req-fips-crypto-bom-1`), and the
per-CVE triage that justified the first move (`docs/misc/doc-fips-provider-cve-triage-2026-09.md`)
is the standing pattern for every later one. The exit ramp in `docker/build-openssl-fips.sh` states
the same rule at the point of use.

#### Detecting when to bump

Four distinct triggers, and they are **not** interchangeable:

| Trigger | Signal | Who sees it |
| --- | --- | --- |
| The release bytes changed | published sha256 no longer matches the pin | `scripts/verify-openssl-release` |
| The signing key was delisted or rotated | pinned primary absent from `doc/fingerprints.txt` **at the tag** | `scripts/verify-openssl-release`; then the key-rotation protocol, `bump-openssl-fips` skill §3a — a human authorizes the new anchor on a written brief (cross-certification from the authoritative bundle, the introducing PR, all release lines switching together); tap#311 tracks the verifier assembling that evidence itself |
| A CVE affects the provider | NVD/CPE match on the SBOM component, then triage | `req-cicd-sbom-3` CPE + a scanner (open) |
| The certificate went Historical | CMVP status for #4282 | **nothing today — NOT OBSERVABLE** |

#### Checked and rejected: a FIPS-provider-specific CPE

The obvious way to kill the false-positive rate is a CPE naming the *provider* rather than the
library. One exists and **must not be used**:

```
cpe:2.3:a:openssl:fips_object_module:-:*:*:*:*:*:*:*
```

| | |
| --- | --- |
| Title | "OpenSSL Project FIPS Object Module" |
| Version dimension | `-` — a single entry, no versions |
| Last modified in NVD | **2008-03-25** |
| CVEs matching | **1** — CVE-2007-5502, a PRNG flaw in FIPS Object Module **1.1.1** |

That is the **OpenSSL 1.x-era FIPS Object Module**, a separately distributed product with its own
certificates. Our `fips.so` is the **3.x FIPS provider**, built from the *main* OpenSSL source tree
by `./Configure enable-fips` — which is why NVD indexes it under `cpe:2.3:a:openssl:openssl`, the
same CPE as the library. Upstream, it is the same source release. **There is no 3.x
provider-specific CPE.**

Declaring the object-module CPE would produce a component matching essentially nothing, forever,
while **looking like coverage** — an SBOM entry with a CPE and a scanner reporting clean. That is a
strict downgrade from the noisy-but-honest `openssl:openssl:<version>`, and precisely the
declaration-that-is-false failure this spec exists to prevent.

**Consequence:** the ~37-of-38 noise ratio is not a defect in our declaration, it is inherent to how
NVD models a provider that ships inside a library release. The narrowing therefore has to happen on
our side, and the `strings fips.so` triage in the `bump-openssl-fips` skill **is our substitute for
a CPE that does not exist**. Do not re-litigate this without new upstream data; it was checked
2026-08-31.

⚠️ **A newer version existing is NOT a trigger.** A routine "3.5.x is available" PR against a pin
frozen by validation is noise, and a channel whose alerts are always closed on sight teaches its
reader to miss the one that matters. Detection here must be **vulnerability-triggered, never
version-triggered** — which is why Renovate is deliberately not pointed at this pin.

#### Running the script

```
scripts/verify-openssl-release              # drift check against the current pin
scripts/verify-openssl-release <version>    # bump helper: print that version's pin values
```

Exit codes are three-valued and distinguishable on purpose: `0` all hold, `1` something CHANGED,
`2` something is NOT OBSERVABLE. A caller must not collapse 1 and 2 — "upstream moved" and "we are
blind" demand different responses, and treating the second as success is the absence-as-evidence
failure this whole spec exists to avoid.

The bump procedure itself is the `bump-openssl-fips` skill, which carries the decision gate, the
transcription steps, the multi-file edit set, and the traps. It is authored as a skill rather than a
doc because it is a rare, high-stakes, AI-operable procedure (`specs/spec-ai-integration.md`).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-fips-pin-currency-1 | Pins are re-assertable on demand | Implemented | A single command re-checks every pinned fact against upstream: the published sha256, the presence of the detached signature, the signer's authorization **at the release tag**, and that the committed key still exports the pinned primary. | `scripts/verify-openssl-release`. Verified by watching it fail, not only pass: a tampered digest, an unauthorized primary, and an unfetchable version each produce the right state. |
| req-fips-pin-currency-2 | The watcher derives the pins it watches | Implemented | The checker MUST read the pins from `docker/build-openssl-fips.sh`, never restate them. | A watcher carrying its own copy of the value it watches is the failure it exists to prevent. |
| req-fips-pin-currency-3 | Three states, never two | Implemented | Every check reports HOLDS / CHANGED / **NOT OBSERVABLE**, with distinct exit codes. Upstream data whose *shape* is unrecognised reads as NOT OBSERVABLE, never as a value. | Earned: the `.sha256` asset format is not stable across releases (3.0.9 publishes a bare digest, 3.0.16 publishes `<digest>  <filename>`), and the naive parse produced a plausible wrong pin. |
| req-fips-pin-currency-4 | A bump is transcribed, never typed | Implemented | Bump mode prints the target version's pin values from upstream, and prints what remains a human decision (certificate status or a recorded security-driven move, signer change, the SBOM fields). | It MUST NOT edit files or open PRs: moving off a validated module is a re-validation decision, and a bot doing it quietly would be the wrong artifact entirely. |
| req-fips-pin-currency-5 | The check runs without being remembered | Proposed | The drift check runs on a schedule and raises where a human sees it. | Open — tap#231. Until it lands, the pins are only as current as the last time somebody ran the command. |
| req-fips-pin-currency-6 | Certificate status is observable | Proposed | Whether the pinned version's CMVP certificate is still Active is checkable, or is reported NOT OBSERVABLE. | Open as automation. Observed by hand 2026-09-02 from the certificate pages: #4282 (3.0.8/3.0.9, FIPS 140-2) is Active with **sunset 2026-09-21**; #4985 (3.1.2, FIPS 140-3) is Active, sunset 2030-03-10 — both transcribed into `OSSL_CMVP_VALIDATED`. The certificate page is plain HTML and readable; nothing schedules the read. |
| req-fips-pin-currency-7 | Provider-level CVE triage | Implemented | Because no FIPS-provider-specific CPE exists, a CVE matched against the library CPE MUST be triaged against the shipped module before it is acted on — ask the binary (`strings fips.so`), not the description, and OpenSSL's own advisory boundary sentence where it exists. | The `bump-openssl-fips` skill carries the procedure; `docs/misc/doc-fips-provider-cve-triage-2026-09.md` is the worked instance (46 matches: 5 inside, 41 outside, 0 not determinable) and the standing pattern. Without this step the channel is noise and gets ignored. |
| req-fips-pin-currency-8 | Validation claims derive from the pin | Implemented | Whether the shipped provider is CMVP-validated, and under which certificate, is DERIVED from `docker/build-openssl-fips.sh` (`OSSL_VERSION` against the `OSSL_CMVP_VALIDATED` table, via `tap.fips_pins`) by the crypto-BOM, the SBOM's `tap:fips-validation` property, and the README's status clause. A hand-written `CMVP #NNNN` or "FIPS-validated" in those surfaces that disagrees with the derivation fails; an unvalidated version is the distinct FIPS_MODE_UNVALIDATED_BUILD state, never VALIDATED; at boot the classification follows the ACTIVE provider's version and a pin/active mismatch is recorded in the report (not observable → unclassified, refused). | `tap.guards.fips_claims` (per-commit), `scripts/sbom/generate.py` (fail-closed at publish), `tap.crypto_bom.shipped_provider_finding` (boot, FIPS mode). Presence-is-not-correctness applied to the compliance claim itself: D17 makes the claim false the day the pin moves, so the claim must be derived, not written. |

---

## FIPS Requirement Map

The authoritative inventory of every FIPS requirement in the codebase. Requirements **owned here** carry
the full contract above; requirements **homed elsewhere** keep their structural spec (the base-image
build recipe belongs with the base image; the OIDC rescue with auth; the manifest declaration with the
manifest) and are indexed here so the whole FIPS posture reads from one place. Adding a FIPS requirement
anywhere requires adding its row here in the same change.

| Requirement | Home spec | What it covers |
| --- | --- | --- |
| `req-fips-crypto-bom` (+ `-ci`, `-conformance`, `-system-gate`, `-waivers`, `-jvm`) | **this spec** | The crypto Bill-of-Materials: scanner, registry, CI gate, per-plugin conformance, boot-time global gate, operator waivers, JVM tripwire. |
| `req-fips-optout-inventory` | **this spec** | The `default` provider beside `fips` under `fips=yes`, the inventory of every explicit FIPS opt-out with its reviewed reason, and the build-time proof that an ordinary request is still served only by the FIPS module. |
| `req-fips-pin-currency` | **this spec** | Re-asserting the validated module's pins against upstream, the four bump triggers, and the transcribe-don't-type bump path (`scripts/verify-openssl-release` + the `bump-openssl-fips` skill). |
| `req-cicd-base-image-lifecycle-3` | [spec-cicd-hardening.md](spec-cicd-hardening.md) | Wolfi is the standard base — chosen partly for in-image, host-independent FIPS (also for Python-currency + CVE floor). |
| `req-cicd-base-image-lifecycle-5` | [spec-cicd-hardening.md](spec-cicd-hardening.md) | The FIPS crypto recipe: self-built OpenSSL FIPS provider at the pinned version (validation derived, D17) on web + DB, `fipsinstall` in-image, `--no-binary cryptography`, `psycopg[c]` (system libpq), Postgres `--encoding=UTF8 --locale=C`. |
| `req-cicd-base-image-lifecycle-6` | [spec-cicd-hardening.md](spec-cicd-hardening.md) | The build flag (`ARG TAP_FIPS`, default 1) + machine-legible mode (`org.tap.fips` label, `TAP_FIPS_MODE`) + the fail-closed `tap.fips` boot self-check. |
| `req-tap-auth-google-oidc-fips-algorithm` | [spec-tap-auth-v0.md](../tap_auth/specs/spec-tap-auth-v0.md) | The OIDC crypto-error rescue: a FIPS/algorithm clash during login (`ES256K`, RSA<2048) renders a branded 502 instead of an uncaught 500. |
| `req-tap-plugin-manifest-v0-fips` | [spec-tap-plugin-manifest-v0.md](../tap_plugins/specs/spec-tap-plugin-manifest-v0.md) | The plugin author's `[fips]` declaration (`compatible` / `uses-nonvalidated` + reason) — the "declare" half of declare-vs-decide, verified by conformance. |

## Open risks

Owned in full by the assessment record (doc §7); named here so the posture stays honest:

- **OE vendor-affirmed portability** (doc §7.1) — accepted + owned; not a blocker. Fallback ladder is a
  base-image swap, not a rewrite.
- **`usedforsecurity=False`** reaches the `default` provider, and from there any algorithm (D21) — permitted for non-security uses, and every one is inventoried with its reason (`req-fips-optout-inventory`).
- **`_blake2`** is a built-in non-validated hash, importable though unused (doc §7.3).
- **Dependency drift** — a new bare `hashlib.md5()`/`SELECT md5()` in a dependency is a boot-breaking
  regression under FIPS; caught by the boot self-check + `F13`/`F16` (doc §7.4).
- **CI dual-gating** of both `TAP_FIPS` variants is still pending (doc §7.6).
- **Per-runtime runtime self-checks** — `tap.fips` is the Python/OpenSSL instance of a general pattern;
  an in-boundary Go binary needs `GODEBUG=fips140=on` + a self-test, a JVM needs BC-FIPS, Rust needs
  aws-lc-rs FIPS mode. Deferred until a non-Python runtime enters the boundary.
