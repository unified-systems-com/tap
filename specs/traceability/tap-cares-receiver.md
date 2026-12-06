<!-- GENERATED TRACEABILITY FRAGMENT — manage.py guards --sync-accounting / --sync-evidence; do not hand-edit -->

# `tap_cares/specs/spec-tap-cares-receiver.md`

| Bucket | Count |
| --- | ---: |
| mapped | 13 |
| unbuilt | 4 |
| 0-ACID (payable) | 0 |

## Evidence

| Requirement | Declared | Derived | Implementation | Verified by |
| --- | --- | --- | --- | --- |
| `req-tap-cares-receiver-activation` | Implemented | Verified | `serving_state`, `_switch` | `req-tap-cares-receiver-activation-1`, `req-tap-cares-receiver-activation-2`, `req-tap-cares-receiver-activation-3`, `req-tap-cares-receiver-activation-4`, `req-tap-cares-receiver-activation-5`, `req-tap-cares-receiver-activation-6`, `req-tap-cares-receiver-activation-7`, `req-tap-cares-receiver-activation-8` |
| `req-tap-cares-receiver-actor` | In Development | Tested | — | `req-tap-cares-receiver-actor-11`, `req-tap-cares-receiver-actor-12`, `req-tap-cares-receiver-actor-13`, `req-tap-cares-receiver-actor-14`, `req-tap-cares-receiver-actor-15`, `req-tap-cares-receiver-actor-16`, `req-tap-cares-receiver-actor-17`, `req-tap-cares-receiver-actor-4` |
| `req-tap-cares-receiver-amendments` | Implemented | Tested | — | `req-tap-cares-receiver-amendments-1`, `req-tap-cares-receiver-amendments-2` |
| `req-tap-cares-receiver-authenticators` | In Development | Tested | — | `req-tap-cares-receiver-authenticators-1`, `req-tap-cares-receiver-authenticators-3`, `req-tap-cares-receiver-authenticators-4` |
| `req-tap-cares-receiver-class` | Implemented | Verified | `receiver_class_problems` | `req-tap-cares-receiver-class-1`, `req-tap-cares-receiver-class-2`, `req-tap-cares-receiver-class-3`, `req-tap-cares-receiver-class-4` |
| `req-tap-cares-receiver-context` | Implemented | Verified | `ReceptionContext` | `req-tap-cares-receiver-context-1`, `req-tap-cares-receiver-context-2`, `req-tap-cares-receiver-context-3`, `req-tap-cares-receiver-context-4` |
| `req-tap-cares-receiver-gate` | In Development | Verified | `ReceiverGateMiddleware` | `req-tap-cares-receiver-gate-1`, `req-tap-cares-receiver-gate-10`, `req-tap-cares-receiver-gate-12`, `req-tap-cares-receiver-gate-14`, `req-tap-cares-receiver-gate-2`, `req-tap-cares-receiver-gate-3`, `req-tap-cares-receiver-gate-4`, `req-tap-cares-receiver-gate-5` |
| `req-tap-cares-receiver-limits` | In Development | Verified | `read_body` | `req-tap-cares-receiver-limits-1`, `req-tap-cares-receiver-limits-11`, `req-tap-cares-receiver-limits-2` |
| `req-tap-cares-receiver-node` | Implemented | Verified | `register_receiver`, `reconcile_receiver_nodes` | `req-tap-cares-receiver-node-1`, `req-tap-cares-receiver-node-2`, `req-tap-cares-receiver-node-3`, `req-tap-cares-receiver-node-4`, `req-tap-cares-receiver-node-5` |
| `req-tap-cares-receiver-protocol` | In Development | Verified | `register_protocol_handler` | `req-tap-cares-receiver-protocol-1`, `req-tap-cares-receiver-protocol-3`, `req-tap-cares-receiver-protocol-5`, `req-tap-cares-receiver-protocol-6`, `req-tap-cares-receiver-protocol-7`, `req-tap-cares-receiver-protocol-8` |
| `req-tap-cares-receiver-record` | In Development | Verified | `ReceptionContext.submit_grift` | `req-tap-cares-receiver-record-1`, `req-tap-cares-receiver-record-10`, `req-tap-cares-receiver-record-11`, `req-tap-cares-receiver-record-12`, `req-tap-cares-receiver-record-13`, `req-tap-cares-receiver-record-14`, `req-tap-cares-receiver-record-15`, `req-tap-cares-receiver-record-2`, `req-tap-cares-receiver-record-3`, `req-tap-cares-receiver-record-4`, `req-tap-cares-receiver-record-5`, `req-tap-cares-receiver-record-6`, `req-tap-cares-receiver-record-7`, `req-tap-cares-receiver-record-8`, `req-tap-cares-receiver-record-9` |
| `req-tap-cares-receiver-sample` | In Development | Verified | `SampleReceiver` | `req-tap-cares-receiver-sample-1`, `req-tap-cares-receiver-sample-2` |
| `req-tap-cares-receiver-shape` | In Development | Tested | — | `req-tap-cares-receiver-shape-2`, `req-tap-cares-receiver-shape-3` |
