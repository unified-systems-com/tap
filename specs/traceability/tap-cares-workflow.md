<!-- GENERATED TRACEABILITY FRAGMENT — manage.py guards --sync-accounting / --sync-evidence; do not hand-edit -->

# `tap_cares/specs/spec-tap-cares-workflow.md`

| Bucket | Count |
| --- | ---: |
| mapped | 4 |
| unbuilt | 12 |
| 0-ACID (payable) | 0 |

## Evidence

| Requirement | Declared | Derived | Implementation | Verified by |
| --- | --- | --- | --- | --- |
| `req-tap-cares-workflow-entry` | Proposed | Implemented | `run_workflow` | — |
| `req-tap-cares-workflow-node` | Proposed | Implemented | `reconcile_workflow_nodes` | — |
| `req-tap-cares-workflow-queue` | Proposed | Tested | — | `req-tap-cares-workflow-queue-1`, `req-tap-cares-workflow-queue-2` |
| `req-tap-cares-workflow-schedule` | Proposed | Verified | `evaluate_tick` | `req-tap-cares-workflow-schedule-1`, `req-tap-cares-workflow-schedule-2` |
