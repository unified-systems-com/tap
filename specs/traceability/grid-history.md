<!-- GENERATED TRACEABILITY FRAGMENT — manage.py guards --sync-accounting / --sync-evidence; do not hand-edit -->

# `tap_grid/specs/spec-grid-history.md`

| Bucket | Count |
| --- | ---: |
| mapped | 9 |
| unbuilt | 3 |
| 0-ACID (payable) | 0 |

## Evidence

| Requirement | Declared | Derived | Implementation | Verified by |
| --- | --- | --- | --- | --- |
| `req-grid-history-as-of` | Implemented | Verified | `_read_as_of` | `req-grid-history-as-of-1`, `req-grid-history-as-of-10`, `req-grid-history-as-of-11`, `req-grid-history-as-of-13`, `req-grid-history-as-of-14`, `req-grid-history-as-of-15`, `req-grid-history-as-of-2`, `req-grid-history-as-of-3`, `req-grid-history-as-of-4`, `req-grid-history-as-of-5`, `req-grid-history-as-of-6`, `req-grid-history-as-of-7`, `req-grid-history-as-of-8`, `req-grid-history-as-of-9` |
| `req-grid-history-event-time` | In Development | Implemented | `fill_history_row`, `missing_columns` | — |
| `req-grid-history-fields` | Implemented | Verified | `history_field_problems` | `req-grid-history-fields-1`, `req-grid-history-fields-2`, `req-grid-history-fields-3` |
| `req-grid-history-optout` | Implemented | Verified | `TapHistoricalRecords.finalize`, `history_agreement_problems` | `req-grid-history-optout-1`, `req-grid-history-optout-10`, `req-grid-history-optout-2`, `req-grid-history-optout-3`, `req-grid-history-optout-4`, `req-grid-history-optout-5`, `req-grid-history-optout-6`, `req-grid-history-optout-7`, `req-grid-history-optout-8`, `req-grid-history-optout-9` |
| `req-grid-history-query` | Implemented | Verified | `_Bounds.keeps` | `req-grid-history-query-1`, `req-grid-history-query-10`, `req-grid-history-query-11`, `req-grid-history-query-12`, `req-grid-history-query-2`, `req-grid-history-query-3`, `req-grid-history-query-4`, `req-grid-history-query-5`, `req-grid-history-query-6`, `req-grid-history-query-7`, `req-grid-history-query-8`, `req-grid-history-query-9` |
| `req-grid-history-reobservation` | In Development | Implemented | `classify` | — |
| `req-grid-history-timeline` | Implemented | Verified | `timeline` | `req-grid-history-timeline-1`, `req-grid-history-timeline-10`, `req-grid-history-timeline-11`, `req-grid-history-timeline-12`, `req-grid-history-timeline-2`, `req-grid-history-timeline-3`, `req-grid-history-timeline-4`, `req-grid-history-timeline-5`, `req-grid-history-timeline-6`, `req-grid-history-timeline-7`, `req-grid-history-timeline-8`, `req-grid-history-timeline-9` |
| `req-grid-history-timelines` | Implemented | Verified | `timelines` | `req-grid-history-timelines-1`, `req-grid-history-timelines-10`, `req-grid-history-timelines-2`, `req-grid-history-timelines-3`, `req-grid-history-timelines-4`, `req-grid-history-timelines-5`, `req-grid-history-timelines-6`, `req-grid-history-timelines-7`, `req-grid-history-timelines-8`, `req-grid-history-timelines-9` |
| `req-grid-history-version` | Implemented | Tested | — | `req-grid-history-version-5`, `req-grid-history-version-6`, `req-grid-history-version-7`, `req-grid-history-version-8` |
