<!-- GENERATED TRACEABILITY FRAGMENT — manage.py guards --sync-accounting / --sync-evidence; do not hand-edit -->

# `tap_cares/specs/spec-tap-cares-receiver.md`

| Bucket | Count |
| --- | ---: |
| mapped | 6 |
| excluded | 1 |
| 0-ACID (payable) | 0 |

## Exclusions

Reasons verbatim from each `Trace:` line; ⚠ marks zero-ACID exempt.

| RID | Category | 0-ACID | Reason |
| --- | --- | :---: | --- |
| `req-tap-cares-receiver-amendments` | process |  | amendments carried in the pull requests that land this spec; the amended specs and the receiver branch at each listed site are the record |

## Evidence

| Requirement | Declared | Derived | Implementation | Verified by |
| --- | --- | --- | --- | --- |
| `req-tap-cares-receiver-actor` | Implemented | Tested | — | `req-tap-cares-receiver-actor-11`, `req-tap-cares-receiver-actor-12`, `req-tap-cares-receiver-actor-13` |
| `req-tap-cares-receiver-node` | Implemented | Verified | `reconcile_receiver_nodes` | `req-tap-cares-receiver-node-6`, `req-tap-cares-receiver-node-7` |
| `req-tap-cares-receiver-record` | Implemented | Verified | `Reception` | `req-tap-cares-receiver-record-16`, `req-tap-cares-receiver-record-17`, `req-tap-cares-receiver-record-18` |
| `req-tap-cares-receiver-sample` | Implemented | Verified | `sample_receiver` | `req-tap-cares-receiver-sample-1`, `req-tap-cares-receiver-sample-2` |
| `req-tap-cares-receiver-settings` | Implemented | Verified | `declaration_of`, `route_settings` | `req-tap-cares-receiver-settings-1`, `req-tap-cares-receiver-settings-2` |
| `req-tap-cares-receiver-shape` | Implemented | Verified | `targets_a_receiver` | `req-tap-cares-receiver-shape-3` |
