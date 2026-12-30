<!-- GENERATED TRACEABILITY FRAGMENT — manage.py guards --sync-accounting / --sync-evidence; do not hand-edit -->

# `specs/spec-tap-boot-v0.md`

| Bucket | Count |
| --- | ---: |
| mapped | 18 |
| excluded | 1 |
| unbuilt | 6 |
| unaccounted | 8 |
| 0-ACID (payable) | 0 |

## Exclusions

Reasons verbatim from each `Trace:` line; ⚠ marks zero-ACID exempt.

| RID | Category | 0-ACID | Reason |
| --- | --- | :---: | --- |
| `req-boot-spawn-bridge` | non-python |  | scripts/spawn-session.sh |

## Evidence

| Requirement | Declared | Derived | Implementation | Verified by |
| --- | --- | --- | --- | --- |
| `req-boot-ai-section` | Implemented | Verified | `bounds_from_section` | `req-boot-ai-section-1`, `req-boot-ai-section-2`, `req-boot-ai-section-3`, `req-boot-ai-section-4`, `req-boot-ai-section-5`, `req-boot-ai-section-6` |
| `req-boot-api-routes` | In Development | Verified | `apply_routes` | `req-boot-api-routes-2`, `req-boot-api-routes-3`, `req-boot-api-routes-4`, `req-boot-api-routes-5`, `req-boot-api-routes-6`, `req-boot-api-routes-7`, `req-boot-api-routes-8` |
| `req-boot-app` | Implemented | Implemented | `<module>`, `<module>` | — |
| `req-boot-phases` | Implemented | Verified | `<module>` | `req-boot-phases-5`, `req-boot-phases-6`, `req-boot-phases-7`, `req-boot-phases-8` |
| `req-boot-profile` | Implemented | Verified | `<module>` | `req-boot-profile-6` |
| `req-boot-record-operator` | Proposed | Tested | — | `req-boot-record-operator-1`, `req-boot-record-operator-2` |
| `req-boot-release-tagged-last` | Implemented | Tested | — | `req-boot-release-tagged-last-1`, `req-boot-release-tagged-last-2`, `req-boot-release-tagged-last-3`, `req-boot-release-tagged-last-4`, `req-boot-release-tagged-last-5`, `req-boot-release-tagged-last-6` |
| `req-boot-required-secrets` | Implemented | Verified | `<module>` | `req-boot-required-secrets-10`, `req-boot-required-secrets-3`, `req-boot-required-secrets-4`, `req-boot-required-secrets-7`, `req-boot-required-secrets-8`, `req-boot-required-secrets-9` |
| `req-boot-reset-baselines` | In Development | Tested | — | `req-boot-reset-baselines-1`, `req-boot-reset-baselines-2`, `req-boot-reset-baselines-3` |
| `req-boot-schema-floor` | In Development | Tested | — | `req-boot-schema-floor-1`, `req-boot-schema-floor-10`, `req-boot-schema-floor-2`, `req-boot-schema-floor-3`, `req-boot-schema-floor-4`, `req-boot-schema-floor-5`, `req-boot-schema-floor-6`, `req-boot-schema-floor-7`, `req-boot-schema-floor-8`, `req-boot-schema-floor-9` |
| `req-boot-schema-from-models` | Implemented | Verified | `<module>`, `<module>` | `req-boot-schema-from-models-1`, `req-boot-schema-from-models-2`, `req-boot-schema-from-models-3`, `req-boot-schema-from-models-4`, `req-boot-schema-from-models-5`, `req-boot-schema-from-models-6` |
| `req-boot-search-role` | Implemented | Implemented | `<module>` | — |
| `req-boot-shallow-reload` | Implemented | Verified | `_reload_model` | `req-boot-shallow-reload-1`, `req-boot-shallow-reload-2`, `req-boot-shallow-reload-3`, `req-boot-shallow-reload-4`, `req-boot-shallow-reload-5`, `req-boot-shallow-reload-6` |
| `req-boot-snapshot` | Proposed | Tested | — | `req-boot-snapshot-3` |
| `req-boot-upgrade-parity` | Implemented | Verified | `upgraded` | `req-boot-upgrade-parity-1`, `req-boot-upgrade-parity-10`, `req-boot-upgrade-parity-2`, `req-boot-upgrade-parity-3`, `req-boot-upgrade-parity-4`, `req-boot-upgrade-parity-5`, `req-boot-upgrade-parity-6`, `req-boot-upgrade-parity-7`, `req-boot-upgrade-parity-8`, `req-boot-upgrade-parity-9` |
| `req-boot-variable-resolution` | Implemented | Verified | `Command.handle`, `resolve_var` | `req-boot-variable-resolution-1`, `req-boot-variable-resolution-10`, `req-boot-variable-resolution-2`, `req-boot-variable-resolution-5`, `req-boot-variable-resolution-6`, `req-boot-variable-resolution-7`, `req-boot-variable-resolution-8`, `req-boot-variable-resolution-9` |
| `req-boot-web-branding` | Implemented | Verified | `branding_from_section` | `req-boot-web-branding-1`, `req-boot-web-branding-3`, `req-boot-web-branding-4`, `req-boot-web-branding-5`, `req-boot-web-branding-6`, `req-boot-web-branding-7` |
| `req-boot-web-section` | Implemented | Verified | `landing_from_section` | `req-boot-web-section-1`, `req-boot-web-section-2`, `req-boot-web-section-3`, `req-boot-web-section-4` |
