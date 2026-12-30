<!-- GENERATED TRACEABILITY FRAGMENT — manage.py guards --sync-accounting / --sync-evidence; do not hand-edit -->

# `tap_cares/specs/spec-tap-cares-run-configuration.md`

| Bucket | Count |
| --- | ---: |
| mapped | 5 |
| unbuilt | 19 |
| 0-ACID (payable) | 0 |

## Evidence

| Requirement | Declared | Derived | Implementation | Verified by |
| --- | --- | --- | --- | --- |
| `req-tap-cares-runconfig-credential` | Proposed | Implemented | `secret_scope_problem` | — |
| `req-tap-cares-runconfig-model` | Proposed | Implemented | `RunConfiguration` | — |
| `req-tap-cares-runconfig-reconcile` | Implemented | Verified | `_reconcile_field_failures`, `CollectionContext.reconcile_authority`, `_reconcile_problems`, `_reconcile_config` | `req-tap-cares-runconfig-reconcile-1`, `req-tap-cares-runconfig-reconcile-2`, `req-tap-cares-runconfig-reconcile-5`, `req-tap-cares-runconfig-reconcile-6`, `req-tap-cares-runconfig-reconcile-8`, `req-tap-cares-runconfig-reconcile-9` |
| `req-tap-cares-runconfig-schema-migration` | Proposed | Implemented | `state_of` | — |
| `req-tap-cares-runconfig-web` | In Development | Implemented | `form_class_for`, `run_status_of` | — |
