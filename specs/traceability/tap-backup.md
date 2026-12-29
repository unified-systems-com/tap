<!-- GENERATED TRACEABILITY FRAGMENT — manage.py guards --sync-accounting / --sync-evidence; do not hand-edit -->

# `specs/spec-tap-backup.md`

| Bucket | Count |
| --- | ---: |
| mapped | 17 |
| unbuilt | 8 |
| retired | 1 |
| 0-ACID (payable) | 0 |

## Evidence

| Requirement | Declared | Derived | Implementation | Verified by |
| --- | --- | --- | --- | --- |
| `req-tap-backup-boot` | Proposed | Verified | `boot_profiles` | `req-tap-backup-boot-1` |
| `req-tap-backup-command` | Proposed | Verified | `main` | `req-tap-backup-command-1`, `req-tap-backup-command-2`, `req-tap-backup-command-3`, `req-tap-backup-command-4`, `req-tap-backup-command-5` |
| `req-tap-backup-consistency` | Proposed | Verified | `check_maintenance` | `req-tap-backup-consistency-1`, `req-tap-backup-consistency-2`, `req-tap-backup-consistency-3`, `req-tap-backup-consistency-4` |
| `req-tap-backup-database` | Proposed | Verified | `run_pg_dump` | `req-tap-backup-database-1`, `req-tap-backup-database-2`, `req-tap-backup-database-3`, `req-tap-backup-database-4` |
| `req-tap-backup-declarations` | Proposed | Verified | `plan_create` | `req-tap-backup-declarations-1`, `req-tap-backup-declarations-2`, `req-tap-backup-declarations-3` |
| `req-tap-backup-env` | Proposed | Verified | `environment_member`, `EnvRegistryGuard.check` | `req-tap-backup-env-1`, `req-tap-backup-env-2`, `req-tap-backup-env-3`, `req-tap-backup-env-4`, `req-tap-backup-env-6`, `req-tap-backup-env-7` |
| `req-tap-backup-file-store` | Proposed | Verified | `copy_file_store` | `req-tap-backup-file-store-1`, `req-tap-backup-file-store-2`, `req-tap-backup-file-store-3` |
| `req-tap-backup-forensic-default` | Proposed | Verified | `contents` | `req-tap-backup-forensic-default-1`, `req-tap-backup-forensic-default-2`, `req-tap-backup-forensic-default-3`, `req-tap-backup-forensic-default-4`, `req-tap-backup-forensic-default-5` |
| `req-tap-backup-installation` | Proposed | Verified | `read_installation` | `req-tap-backup-installation-1`, `req-tap-backup-installation-2`, `req-tap-backup-installation-3`, `req-tap-backup-installation-4`, `req-tap-backup-installation-5` |
| `req-tap-backup-integrity` | Proposed | Verified | `sums_text` | `req-tap-backup-integrity-1`, `req-tap-backup-integrity-2`, `req-tap-backup-integrity-3`, `req-tap-backup-integrity-4`, `req-tap-backup-integrity-5` |
| `req-tap-backup-logs` | Proposed | Verified | `read_logs` | `req-tap-backup-logs-1` |
| `req-tap-backup-manifest` | Proposed | Verified | `build_manifest` | `req-tap-backup-manifest-1`, `req-tap-backup-manifest-2`, `req-tap-backup-manifest-3`, `req-tap-backup-manifest-4`, `req-tap-backup-manifest-5` |
| `req-tap-backup-output` | Proposed | Verified | `create` | `req-tap-backup-output-1`, `req-tap-backup-output-2`, `req-tap-backup-output-4`, `req-tap-backup-output-6` |
| `req-tap-backup-plugin-data` | Proposed | Verified | `copy_plugin_data` | `req-tap-backup-plugin-data-1`, `req-tap-backup-plugin-data-2`, `req-tap-backup-plugin-data-3` |
| `req-tap-backup-safe-read` | Proposed | Verified | `extract_checked` | `req-tap-backup-safe-read-1`, `req-tap-backup-safe-read-2`, `req-tap-backup-safe-read-3`, `req-tap-backup-safe-read-4` |
| `req-tap-backup-secrets` | Proposed | Verified | `leak_gate`, `secrets_inventory` | `req-tap-backup-secrets-1`, `req-tap-backup-secrets-2`, `req-tap-backup-secrets-3`, `req-tap-backup-secrets-5`, `req-tap-backup-secrets-6`, `req-tap-backup-secrets-7`, `req-tap-backup-secrets-8`, `req-tap-backup-secrets-9` |
| `req-tap-backup-verify` | Proposed | Tested | — | `req-tap-backup-verify-1` |
