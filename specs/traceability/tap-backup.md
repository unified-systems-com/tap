<!-- GENERATED TRACEABILITY FRAGMENT — manage.py guards --sync-accounting / --sync-evidence; do not hand-edit -->

# `specs/spec-tap-backup.md`

| Bucket | Count |
| --- | ---: |
| mapped | 2 |
| unbuilt | 23 |
| retired | 1 |
| 0-ACID (payable) | 0 |

## Evidence

| Requirement | Declared | Derived | Implementation | Verified by |
| --- | --- | --- | --- | --- |
| `req-tap-backup-database` | Proposed | Verified | `run_pg_dump` | `req-tap-backup-database-1` |
| `req-tap-backup-env` | Proposed | Verified | `EnvRegistryGuard.check` | `req-tap-backup-env-3` |
