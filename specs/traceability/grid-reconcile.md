<!-- GENERATED TRACEABILITY FRAGMENT — manage.py guards --sync-accounting / --sync-evidence; do not hand-edit -->

# `tap_grid/specs/spec-grid-reconcile.md`

| Bucket | Count |
| --- | ---: |
| mapped | 6 |
| doctrine | 1 |
| unbuilt | 5 |
| 0-ACID (payable) | 0 |

## Evidence

| Requirement | Declared | Derived | Implementation | Verified by |
| --- | --- | --- | --- | --- |
| `req-grid-reconcile-candidates` | Implemented | Verified | `derive_candidates` | `req-grid-reconcile-candidates-1`, `req-grid-reconcile-candidates-2`, `req-grid-reconcile-candidates-3`, `req-grid-reconcile-candidates-4`, `req-grid-reconcile-candidates-5`, `req-grid-reconcile-candidates-6` |
| `req-grid-reconcile-edge-authority` | Implemented | Verified | `_apply_authority_claims` | `req-grid-reconcile-edge-authority-12`, `req-grid-reconcile-edge-authority-13`, `req-grid-reconcile-edge-authority-14`, `req-grid-reconcile-edge-authority-15`, `req-grid-reconcile-edge-authority-7`, `req-grid-reconcile-edge-authority-8`, `req-grid-reconcile-edge-authority-9` |
| `req-grid-reconcile-ended-by` | Implemented | Verified | `_ended_elsewhere` | `req-grid-reconcile-ended-by-1`, `req-grid-reconcile-ended-by-2`, `req-grid-reconcile-ended-by-3`, `req-grid-reconcile-ended-by-4`, `req-grid-reconcile-ended-by-5`, `req-grid-reconcile-ended-by-6` |
| `req-grid-reconcile-evidence` | Implemented | Tested | — | `req-grid-reconcile-evidence-1`, `req-grid-reconcile-evidence-2`, `req-grid-reconcile-evidence-3`, `req-grid-reconcile-evidence-4`, `req-grid-reconcile-evidence-5`, `req-grid-reconcile-evidence-6`, `req-grid-reconcile-evidence-7` |
| `req-grid-reconcile-falsifier` | Implemented | Verified | `classify`, `falsify_candidates` | `req-grid-reconcile-falsifier-1`, `req-grid-reconcile-falsifier-2`, `req-grid-reconcile-falsifier-3`, `req-grid-reconcile-falsifier-4`, `req-grid-reconcile-falsifier-6`, `req-grid-reconcile-falsifier-7`, `req-grid-reconcile-falsifier-8`, `req-grid-reconcile-falsifier-9` |
| `req-grid-reconcile-verb` | Implemented | Verified | `reconcile` | `req-grid-reconcile-verb-1`, `req-grid-reconcile-verb-2`, `req-grid-reconcile-verb-3`, `req-grid-reconcile-verb-4`, `req-grid-reconcile-verb-5`, `req-grid-reconcile-verb-6`, `req-grid-reconcile-verb-7`, `req-grid-reconcile-verb-8`, `req-grid-reconcile-verb-9` |
