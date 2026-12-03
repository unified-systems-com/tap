<!-- GENERATED TRACEABILITY FRAGMENT — manage.py guards --sync-accounting / --sync-evidence; do not hand-edit -->

# `tap_grid/specs/spec-grid-history.md`

| Bucket | Count |
| --- | ---: |
| mapped | 4 |
| unbuilt | 5 |
| 0-ACID (payable) | 0 |

## Evidence

| Requirement | Declared | Derived | Implementation | Verified by |
| --- | --- | --- | --- | --- |
| `req-grid-history-event-time` | In Development | Implemented | `fill_history_row`, `missing_columns` | — |
| `req-grid-history-optout` | Implemented | Verified | `TapHistoricalRecords.finalize`, `history_agreement_problems` | `req-grid-history-optout-1`, `req-grid-history-optout-10`, `req-grid-history-optout-2`, `req-grid-history-optout-3`, `req-grid-history-optout-4`, `req-grid-history-optout-5`, `req-grid-history-optout-6`, `req-grid-history-optout-7`, `req-grid-history-optout-8`, `req-grid-history-optout-9` |
| `req-grid-history-reobservation` | In Development | Implemented | `classify` | — |
| `req-grid-history-version` | Implemented | Tested | — | `req-grid-history-version-5`, `req-grid-history-version-6`, `req-grid-history-version-7`, `req-grid-history-version-8` |
