<!-- GENERATED TRACEABILITY FRAGMENT — manage.py guards --sync-accounting / --sync-evidence; do not hand-edit -->

# `tap_cares/specs/spec-tap-cares-run-configuration.md`

| Bucket | Count |
| --- | ---: |
| mapped | 6 |
| unbuilt | 18 |
| 0-ACID (payable) | 0 |

## Evidence

| Requirement | Declared | Derived | Implementation | Verified by |
| --- | --- | --- | --- | --- |
| `req-tap-cares-runconfig-credential` | Proposed | Implemented | `secret_scope_problem` | — |
| `req-tap-cares-runconfig-model` | Proposed | Implemented | `RunConfiguration` | — |
| `req-tap-cares-runconfig-reconcile` | Implemented | Verified | `_reconcile_field_failures`, `CollectionContext.reconcile_authority`, `_reconcile_config` | `req-tap-cares-runconfig-reconcile-1`, `req-tap-cares-runconfig-reconcile-2`, `req-tap-cares-runconfig-reconcile-5`, `req-tap-cares-runconfig-reconcile-6`, `req-tap-cares-runconfig-reconcile-8`, `req-tap-cares-runconfig-reconcile-9` |
| `req-tap-cares-runconfig-schema-migration` | Proposed | Implemented | `state_of` | — |
| `req-tap-cares-runconfig-stamp-dimensions` | In Development | Verified | `stamp_problems` | `req-tap-cares-runconfig-stamp-dimensions-1`, `req-tap-cares-runconfig-stamp-dimensions-10`, `req-tap-cares-runconfig-stamp-dimensions-11`, `req-tap-cares-runconfig-stamp-dimensions-12`, `req-tap-cares-runconfig-stamp-dimensions-13`, `req-tap-cares-runconfig-stamp-dimensions-2`, `req-tap-cares-runconfig-stamp-dimensions-3`, `req-tap-cares-runconfig-stamp-dimensions-4`, `req-tap-cares-runconfig-stamp-dimensions-5`, `req-tap-cares-runconfig-stamp-dimensions-6`, `req-tap-cares-runconfig-stamp-dimensions-7`, `req-tap-cares-runconfig-stamp-dimensions-8`, `req-tap-cares-runconfig-stamp-dimensions-9` |
| `req-tap-cares-runconfig-web` | In Development | Implemented | `form_class_for`, `run_status_of` | — |
