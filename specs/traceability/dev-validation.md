<!-- GENERATED TRACEABILITY FRAGMENT — manage.py guards --sync-accounting / --sync-evidence; do not hand-edit -->

# `specs/spec-dev-validation.md`

| Bucket | Count |
| --- | ---: |
| mapped | 11 |
| excluded | 2 |
| unbuilt | 3 |
| 0-ACID (payable) | 0 |

## Exclusions

Reasons verbatim from each `Trace:` line; ⚠ marks zero-ACID exempt.

| RID | Category | 0-ACID | Reason |
| --- | --- | :---: | --- |
| `req-dev-validation-lean-boot` | non-python |  | scripts/gate-lean |
| `req-dev-validation-promote-hook` | non-python |  | scripts/promote-to-main.sh |

## Evidence

| Requirement | Declared | Derived | Implementation | Verified by |
| --- | --- | --- | --- | --- |
| `req-dev-validation-baseline-owner` | Implemented | Verified | `<module>`, `<module>` | `req-dev-validation-baseline-owner-1`, `req-dev-validation-baseline-owner-2`, `req-dev-validation-baseline-owner-3`, `req-dev-validation-baseline-owner-4`, `req-dev-validation-baseline-owner-5`, `req-dev-validation-baseline-owner-6`, `req-dev-validation-baseline-owner-7`, `req-dev-validation-baseline-owner-8` |
| `req-dev-validation-baseline-vocabulary` | Implemented | Implemented | `missing_baseline_plugins`, `pytest_collection_modifyitems` | — |
| `req-dev-validation-collection-complete` | Implemented | Implemented | `<module>` | — |
| `req-dev-validation-known-broken` | Implemented | Implemented | `<module>` | — |
| `req-dev-validation-map` | Implemented | Implemented | `<module>` | — |
| `req-dev-validation-mypy-ratchet` | Implemented | Verified | `<module>` | `req-dev-validation-mypy-ratchet-4` |
| `req-dev-validation-product-line-lanes` | Proposed | Tested | — | `req-dev-validation-product-line-lanes-1`, `req-dev-validation-product-line-lanes-11`, `req-dev-validation-product-line-lanes-12`, `req-dev-validation-product-line-lanes-13`, `req-dev-validation-product-line-lanes-14`, `req-dev-validation-product-line-lanes-15`, `req-dev-validation-product-line-lanes-7`, `req-dev-validation-product-line-lanes-8`, `req-dev-validation-product-line-lanes-9` |
| `req-dev-validation-ratchet-harness` | Implemented | Verified | `<module>` | `req-dev-validation-ratchet-harness-5` |
| `req-dev-validation-real-backend` | Implemented | Implemented | `<module>` | — |
| `req-dev-validation-smoke-gate` | Implemented | Implemented | `<module>` | — |
| `req-dev-validation-suite-tiers` | Proposed | Tested | — | `req-dev-validation-suite-tiers-6`, `req-dev-validation-suite-tiers-7`, `req-dev-validation-suite-tiers-8`, `req-dev-validation-suite-tiers-9` |
