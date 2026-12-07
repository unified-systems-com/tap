<!-- GENERATED TRACEABILITY FRAGMENT — manage.py guards --sync-accounting / --sync-evidence; do not hand-edit -->

# `tap_api/specs/spec-tap-api-v0.md`

| Bucket | Count |
| --- | ---: |
| mapped | 10 |
| unbuilt | 1 |
| 0-ACID (payable) | 0 |

## Evidence

| Requirement | Declared | Derived | Implementation | Verified by |
| --- | --- | --- | --- | --- |
| `req-tap-api-bearer-audience` | Approved for Development | Verified | `new_api._authz_denied` | `req-tap-api-bearer-audience-1`, `req-tap-api-bearer-audience-2`, `req-tap-api-bearer-audience-3` |
| `req-tap-api-body-bound` | Approved for Development | Tested | — | `req-tap-api-body-bound-1`, `req-tap-api-body-bound-2` |
| `req-tap-api-compat` | Approved for Development | Verified | `apply_deprecations` | `req-tap-api-compat-1`, `req-tap-api-compat-2` |
| `req-tap-api-core-routes` | Approved for Development | Verified | `build_router` | `req-tap-api-core-routes-1`, `req-tap-api-core-routes-2` |
| `req-tap-api-credentials` | Approved for Development | Verified | `operation_kinds` | `req-tap-api-credentials-1`, `req-tap-api-credentials-2`, `req-tap-api-credentials-3`, `req-tap-api-credentials-4`, `req-tap-api-credentials-5` |
| `req-tap-api-reserved-labels` | Approved for Development | Verified | `resolve_mounts` | `req-tap-api-reserved-labels-1`, `req-tap-api-reserved-labels-2` |
| `req-tap-api-route-shape` | Approved for Development | Verified | `new_api`, `docs_access` | `req-tap-api-route-shape-1`, `req-tap-api-route-shape-2`, `req-tap-api-route-shape-4` |
| `req-tap-api-route-switch` | Approved for Development | Verified | `is_serving`, `set_serving` | `req-tap-api-route-switch-1`, `req-tap-api-route-switch-2`, `req-tap-api-route-switch-3`, `req-tap-api-route-switch-4`, `req-tap-api-route-switch-5`, `req-tap-api-route-switch-6`, `req-tap-api-route-switch-7` |
| `req-tap-api-router-hook` | Approved for Development | Verified | `resolve_mounts` | `req-tap-api-router-hook-1`, `req-tap-api-router-hook-2`, `req-tap-api-router-hook-3` |
| `req-tap-api-v1-transition` | Approved for Development | Verified | `v1_dispatch` | `req-tap-api-v1-transition-1`, `req-tap-api-v1-transition-2`, `req-tap-api-v1-transition-3`, `req-tap-api-v1-transition-4`, `req-tap-api-v1-transition-5`, `req-tap-api-v1-transition-6` |
