<!-- GENERATED TRACEABILITY FRAGMENT — manage.py guards --sync-accounting / --sync-evidence; do not hand-edit -->

# `tap_grid/specs/spec-grid-import-grift.md`

| Bucket | Count |
| --- | ---: |
| mapped | 16 |
| unbuilt | 3 |
| unaccounted | 2 |
| 0-ACID (payable) | 4 |

## Evidence

| Requirement | Declared | Derived | Implementation | Verified by |
| --- | --- | --- | --- | --- |
| `req-grid-import-grift-batch` | Implemented | Implemented | `_execute_grift_batch` | — |
| `req-grid-import-grift-batch-scoped-sweep` | Implemented | Implemented | `_run_batch_scoped_sweep` | — |
| `req-grid-import-grift-dangling` | Implemented | Tested | — | `req-grid-import-grift-dangling-1` |
| `req-grid-import-grift-edge-endpoints` | Implemented | Implemented | `_endpoint_key_is_sound`, `_resolve_endpoint_keys` | — |
| `req-grid-import-grift-edge-removal` | Implemented | Implemented | `_parse_identity_removal`, `_resolve_removal_identities` | — |
| `req-grid-import-grift-force-reimport` | Implemented | Tested | — | `req-grid-import-grift-force-reimport-1` |
| `req-grid-import-grift-identity` | Implemented | Verified | `_resolve_ref_identities`, `resolve_refs` | `req-grid-import-grift-identity-1`, `req-grid-import-grift-identity-2`, `req-grid-import-grift-identity-5` |
| `req-grid-import-grift-preflight` | Implemented | Implemented | `_run_preflight` | — |
| `req-grid-import-grift-provenance` | Implemented | Tested | — | `req-grid-import-grift-provenance-1` |
| `req-grid-import-grift-removal-preflight` | Verified | Verified | `_validate_removal_section` | `req-grid-import-grift-removal-preflight-1` |
| `req-grid-import-grift-removals` | Implemented | Tested | — | `req-grid-import-grift-removals-1`, `req-grid-import-grift-removals-2` |
| `req-grid-import-grift-results` | Implemented | Implemented | `GriftImportResult` | — |
| `req-grid-import-grift-retired` | Implemented | Tested | — | `req-grid-import-grift-retired-1`, `req-grid-import-grift-retired-2`, `req-grid-import-grift-retired-3`, `req-grid-import-grift-retired-4` |
| `req-grid-import-grift-scope` | Implemented | Implemented | `<module>` | — |
| `req-grid-import-grift-setresolve` | Implemented | Verified | `resolve_identities`, `find_by_natural_keys`, `resolve_edge_identities`, `existing_entity_ids` | `req-grid-import-grift-setresolve-1`, `req-grid-import-grift-setresolve-2`, `req-grid-import-grift-setresolve-3`, `req-grid-import-grift-setresolve-4` |
| `req-grid-import-grift-sweep-purge` | Implemented | Implemented | `_apply_sweep_purge` | — |
