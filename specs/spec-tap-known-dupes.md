# TAP Intentional Duplication (Known-Dupes) Specification

## Philosophy

The derive-the-same-fact-twice audit (2026-08) established the standing guard: when a fact is
needed in two places, call one function — never copy the logic or re-derive from a different
source. But some duplication is **intentional and structural**: an import boundary makes one
function impossible (settings-free code cannot read Django settings; stage-0 host tools cannot
import venv-only modules; pre-Django code cannot use the Django-side parser). These pairs are
not defects — yet an *undocumented* intentional duplicate is indistinguishable from
drift-in-waiting: the next editor changes one side, nothing points at the partner, and the
divergence class the audit exists to kill is reborn with a clean conscience.

The remedy is the same discipline TAP applies everywhere else (log-site tokens, RID-linked
guards, declare-vs-decide): when we intentionally duplicate, we **flag it, document it, and
track it** — in the code at every site, in the owning spec, and with a guard that makes a
stale or orphaned flag loud. Editing one member of a known-dupe group means putting eyes on
its partners; the tag is how you find them in one grep.

## Goals

|   |   |   |
| :---: | --- | --- |
| 1. | Findable | Every intentional duplicate names a greppable group id; one search finds every partner |
| 2. | Explained | Every site says WHY the duplication is structural (the boundary that forbids one function) |
| 3. | Tracked | The owning spec documents the group; a guard fails on orphaned or undocumented groups |
| 4. | Honest | Anything NOT tagged is claiming to be a single source — the audit treats it as a defect |

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-known-dupes | [Known-Dupe Tagging](#known-dupe-tagging) | Implemented | `TAP-KNOWN-DUPE(<id>)` comment at every intentional-duplicate site; ≥2 sites per id and a spec mention, guard-enforced |

---

### Known-Dupe Tagging
----
RID: `req-tap-known-dupes`

Status: `Implemented`

Every **intentional** duplicate derivation — the same fact computed in two or more places
because a structural boundary (import direction, stage-0 constraints, settings-free contexts)
forbids sharing one function — is marked at **every** participating site with a tag comment:

```python
# TAP-KNOWN-DUPE(<group-id>): <why this cannot share one function; where the partner lives>
```

- **`<group-id>`** is a short kebab-case name shared by every site in the group. The id is
  the link: `grep -rn "TAP-KNOWN-DUPE(<group-id>)"` finds every partner. Ids are stable —
  renaming one is an edit to every site plus the owning spec.
- **The comment carries the why and the partner** in human-readable form, so a reader of one
  site learns the boundary and the counterpart without leaving the file. (The guard checks
  structure — group size and spec mention — not comment prose; the prose quality is a review
  responsibility.)
- **The owning spec documents the group**: the spec section that owns the duplicated fact
  names the tag (the literal `TAP-KNOWN-DUPE(<group-id>)` string appears in exactly the
  spec(s) that own it), so the duplication is part of the requirement's reviewed contract,
  not a code-only aside.
- **The guard (`known-dupes`) enforces the structure**: every group id found in code has
  **≥ 2 code sites** (a singleton means the partner was deleted or never tagged — either way
  the tag is lying, fail) and **≥ 1 spec mention** (an undocumented group is untracked).
  Collapsing a group to one true source means deleting every tag and its spec mention in the
  same change — the guard makes forgetting that loud.
- **Untagged duplication stays a defect.** This spec legitimizes nothing by default: the
  derive-same-fact-twice audit treats any untagged re-derivation as a finding. The tag is a
  narrow, reviewed acknowledgment that ONE specific group is structural — the KNOWN_DUPE
  analog of `# noqa: TAP-LOG-ID`, visible in review and greppable forever.

Current groups (authoritative list is the code — `grep -rn "TAP-KNOWN-DUPE("`):

- `TAP-KNOWN-DUPE(secrets-root)` — the two canonical `TAP_SECRETS_ROOT` lookups
  (`tap/settings.py` inside Django, `tap/secrets_root.py` outside), owned by
  `req-tap-cares-secrets-root-resolution` in `tap_cares/specs/spec-tap-cares-secrets.md`.
- `TAP-KNOWN-DUPE(files-root)` — the two `TAP_FILES_ROOT` reads (`tap/settings.py` inside Django,
  `tap_files/root.py` outside, for the backup tool, which runs without settings), owned by
  `req-tap-files-root` in `specs/spec-tap-file-store.md` (owner ruling Q344a, 2026-12-28).
- `TAP-KNOWN-DUPE(plugin-data-root)` — the two `TAP_PLUGIN_DATA_ROOT` reads (`tap/settings.py` inside
  Django, `tap_plugins/data_root.py` outside, for the backup tool, which runs without settings), owned
  by `req-tap-plugin-datadir-root` in `tap_plugins/specs/spec-tap-plugin-data-directory.md`; the same
  shape as `files-root` (owner ruling Q344a, 2026-12-28).
- `TAP-KNOWN-DUPE(admin-role)` — the two spellings of the `tap_admin` role name
  (`tap_auth/roles.py` `ADMIN_ROLE` in Django, `tap_auth/boot.py` `_ADMIN_ROLE` at
  settings time, where the role registry cannot be imported), owned by
  `req-tap-auth-boot` in `tap_auth/specs/spec-tap-auth-v0.md`.
- `TAP-KNOWN-DUPE(localexec-consent-hash)` — `tap_localexec_hash`, in
  `.githooks/_consent_check.sh` and `scripts/hooks-install`. The installer cannot source
  the hook helper: `spawn-session.sh` invokes the installer automatically, so sourcing the
  surface the user is about to be asked to approve would execute it PRE-CONSENT — top-level
  commands in the helper would run during an ordinary spawn even when the user declines.
  Parity is guard-enforced (`tap/guards/localexec_consent.py`); a drift would record consent
  over one file set and verify another.
- `TAP-KNOWN-DUPE(plugin-slug-alphabet)` — the plugin slug alphabet `[a-z0-9_]+`, spelled
  as `SLUG_ALPHABET_PATTERN` in `tap/plugin_identity.py` and again as the `pattern` on
  both slug-bearing fields of `tap_boot/schemas/boot.schema.json`
  (`install.plugins[].slug`, `population.steps[].plugin`). Two structural walls force it:
  JSON Schema is static data and cannot read a Python constant, and the pre-Django reader
  `tap.preboot` runs before Django exists so it cannot apply a schema at all — yet it is
  precisely where profile slugs reach subprocess argument lists and log records. Unusually
  for this convention the pair is self-checking: `tap/tests/test_plugin_slug_alphabet.py`
  fails if the schema's pattern and the constant ever diverge. Owned by
  `req-boot-install-section` in `specs/spec-tap-boot-v0.md`.
- `TAP-KNOWN-DUPE(boot-source-input-patterns)` — the accepted shapes of the four
  boot-profile source strings pre-boot puts into the `uv pip install` argument list
  (tap#492, tap#512): git `url` (`https://`/`ssh://`, any host), git `rev` (no leading `-`,
  no whitespace or control characters), git `commit` (40-hex lowercase) and wheelhouse
  `version` (PEP 440 character set). The three git shapes are OWNED by `tap/git_pin.py`
  (it builds a `git ls-remote` argv from url and rev itself, so it validates them itself)
  and re-exported, not re-spelled, by `tap/preboot.py`; the wheelhouse shape is pre-boot's.
  Importable as `GIT_SOURCE_URL_PATTERN` / `GIT_SOURCE_REV_PATTERN` /
  `GIT_SOURCE_COMMIT_PATTERN` / `WHEELHOUSE_VERSION_PATTERN` from `tap/preboot.py`, and spelled again as the anchored `pattern` on
  the matching fields of `tap_boot/schemas/boot.schema.json`. Same two walls as
  `plugin-slug-alphabet`: a schema cannot read a Python constant, and pre-boot cannot run a
  schema. Self-checking: `tap/tests/test_preboot_source_inputs.py` fails if a pair
  diverges. Owned by `req-boot-install-section` in `specs/spec-tap-boot-v0.md`.

  Deliberately NOT a member: `fips_waivers[].plugin` in the same schema is named "plugin"
  and carries a slug in the common case, but its contract also admits an fnmatch glob and
  a `dist:<name>` form — applying the alphabet there would silently break documented
  behaviour. A field named for a slug is not necessarily a slug.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-known-dupes-1 | Tag At Every Site | Implemented | Every intentional-duplicate site carries `TAP-KNOWN-DUPE(<id>)` with the shared group id; the comment states why sharing is impossible and where the partner lives. | Prose quality is review-owned. |
| req-tap-known-dupes-2 | No Orphan Groups | Implemented | Every group id present in code has ≥ 2 code sites. A singleton fails the guard — the partner was deleted or never tagged. | The stale-tag detector. |
| req-tap-known-dupes-3 | Spec-Documented Groups | Implemented | Every group id is named (as the literal tag string) in at least one spec file, tying the duplication to a reviewed requirement. | |
| req-tap-known-dupes-4 | Untagged Duplication Stays A Defect | Implemented | The tag legitimizes only its own group; the audit discipline (one function, never re-derive) governs everything untagged. | Doctrine, enforced by audit practice. |

#### Future
- Seed the remaining deliberate shadows from the 2026-08 audit as they are worked: the
  pre-Django `tap-plugin.toml` parsers (audit #6, `tap/plugin_deps.py` + `tap/preboot.py`
  shadowing `tap_plugins/manifest.py`) and the boot-record digest parsing pair (audit #5) if
  its collapse determines the parse must stay duplicated.
- If group counts grow past a handful, consider `manage.py dupes` listing groups with sites —
  derived from the tags, never a second registry.

## Status Vocabulary

| Status States |  |
| --- | --- |
| Proposed |  |
| Approved for Development | Requirement is accepted and ready to be implemented |
| In Development |  |
| Implemented |  |
| Verified |  |
| Refactoring |  |
| Deprecating |  |
| Deprecated | Not part of the current architecture and should not be implemented |

## RID Format

`req-<application>-<specification>-<feature>-<sub-feature>`

## Requirements Format

Requirements use RID sections with Status, prose contract, and Acceptance Criteria tables as
in the other TAP specifications.
