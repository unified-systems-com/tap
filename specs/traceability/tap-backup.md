<!-- GENERATED TRACEABILITY FRAGMENT — manage.py guards --sync-accounting / --sync-evidence; do not hand-edit -->

# `specs/spec-tap-backup.md`

| Bucket | Count |
| --- | ---: |
| mapped | 15 |
| unbuilt | 2 |
| retired | 10 |
| 0-ACID (payable) | 0 |

## Evidence

| Requirement | Declared | Derived | Implementation | Verified by |
| --- | --- | --- | --- | --- |
| `req-tap-backup-boot` | Proposed | Verified | `boot_profiles` | `req-tap-backup-boot-1` |
| `req-tap-backup-command` | Proposed | Verified | `main` | `req-tap-backup-command-1`, `req-tap-backup-command-2`, `req-tap-backup-command-3`, `req-tap-backup-command-4`, `req-tap-backup-command-5` |
| `req-tap-backup-consistency` | Proposed | Verified | `check_services_stopped` | `req-tap-backup-consistency-1`, `req-tap-backup-consistency-2`, `req-tap-backup-consistency-3`, `req-tap-backup-consistency-4` |
| `req-tap-backup-database` | Proposed | Verified | `run_pg_dump` | `req-tap-backup-database-1`, `req-tap-backup-database-2`, `req-tap-backup-database-4` |
| `req-tap-backup-declarations` | Proposed | Verified | `plan_create` | `req-tap-backup-declarations-1`, `req-tap-backup-declarations-2`, `req-tap-backup-declarations-3` |
| `req-tap-backup-encryption` | Proposed | Verified | `pack` | `req-tap-backup-encryption-1`, `req-tap-backup-encryption-2`, `req-tap-backup-encryption-3`, `req-tap-backup-encryption-4` |
| `req-tap-backup-env` | Proposed | Verified | `environment_member`, `EnvRegistryGuard.check` | `req-tap-backup-env-1`, `req-tap-backup-env-2`, `req-tap-backup-env-3`, `req-tap-backup-env-4`, `req-tap-backup-env-6`, `req-tap-backup-env-7` |
| `req-tap-backup-integrity` | Proposed | Verified | `sums_text` | `req-tap-backup-integrity-1`, `req-tap-backup-integrity-2`, `req-tap-backup-integrity-3`, `req-tap-backup-integrity-4`, `req-tap-backup-integrity-5` |
| `req-tap-backup-manifest` | Proposed | Verified | `contents` | `req-tap-backup-manifest-1`, `req-tap-backup-manifest-2`, `req-tap-backup-manifest-3`, `req-tap-backup-manifest-4`, `req-tap-backup-manifest-5` |
| `req-tap-backup-output` | Proposed | Verified | `create` | `req-tap-backup-output-1`, `req-tap-backup-output-2`, `req-tap-backup-output-4`, `req-tap-backup-output-6` |
| `req-tap-backup-restore` | Proposed | Verified | `restore` | `req-tap-backup-restore-1`, `req-tap-backup-restore-2`, `req-tap-backup-restore-3`, `req-tap-backup-restore-4`, `req-tap-backup-restore-5`, `req-tap-backup-restore-6`, `req-tap-backup-restore-8` |
| `req-tap-backup-safe-read` | Proposed | Verified | `extract_checked` | `req-tap-backup-safe-read-1`, `req-tap-backup-safe-read-2`, `req-tap-backup-safe-read-3`, `req-tap-backup-safe-read-4` |
| `req-tap-backup-secrets` | Proposed | Verified | `leak_gate` | `req-tap-backup-secrets-1`, `req-tap-backup-secrets-2` |
| `req-tap-backup-verify` | Proposed | Verified | `_check_archive` | `req-tap-backup-verify-1`, `req-tap-backup-verify-2`, `req-tap-backup-verify-3` |
| `req-tap-backup-volumes` | Proposed | Verified | `tar_tree` | `req-tap-backup-volumes-1`, `req-tap-backup-volumes-2` |
