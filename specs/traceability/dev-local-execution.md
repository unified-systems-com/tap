<!-- GENERATED TRACEABILITY FRAGMENT — manage.py guards --sync-accounting / --sync-evidence; do not hand-edit -->

# `specs/spec-dev-local-execution.md`

| Bucket | Count |
| --- | ---: |
| mapped | 5 |
| excluded | 2 |
| doctrine | 3 |
| 0-ACID (payable) | 0 |

## Exclusions

Reasons verbatim from each `Trace:` line; ⚠ marks zero-ACID exempt.

| RID | Category | 0-ACID | Reason |
| --- | --- | :---: | --- |
| `req-dev-localexec-elevated-review` | non-python |  | .github/workflows/product-lines.yml |
| `req-dev-localexec-reconsent` | non-python |  | .githooks/_consent_check.sh |

## Evidence

| Requirement | Declared | Derived | Implementation | Verified by |
| --- | --- | --- | --- | --- |
| `req-dev-localexec-config-not-logic` | In Force | Tested | — | `req-dev-localexec-config-not-logic-1`, `req-dev-localexec-config-not-logic-2` |
| `req-dev-localexec-consent` | Implemented | Tested | — | `req-dev-localexec-consent-1`, `req-dev-localexec-consent-2` |
| `req-dev-localexec-host-syntax-floor` | Implemented | Tested | — | `req-dev-localexec-host-syntax-floor-1`, `req-dev-localexec-host-syntax-floor-2`, `req-dev-localexec-host-syntax-floor-3`, `req-dev-localexec-host-syntax-floor-4`, `req-dev-localexec-host-syntax-floor-5`, `req-dev-localexec-host-syntax-floor-6` |
| `req-dev-localexec-prepush` | Implemented | Verified | `test_the_hook_exists_and_is_executable` | `req-dev-localexec-prepush-3`, `req-dev-localexec-prepush-8`, `req-dev-localexec-prepush-9` |
| `req-dev-localexec-runner-interpreter` | Implemented | Verified | `scan_workflow` | `req-dev-localexec-runner-interpreter-1`, `req-dev-localexec-runner-interpreter-2`, `req-dev-localexec-runner-interpreter-3`, `req-dev-localexec-runner-interpreter-4`, `req-dev-localexec-runner-interpreter-5`, `req-dev-localexec-runner-interpreter-6` |
| `req-dev-localexec-skill-grants` | Implemented | Verified | `SkillConformanceGuard.check` | `req-dev-localexec-skill-grants-1`, `req-dev-localexec-skill-grants-10`, `req-dev-localexec-skill-grants-11`, `req-dev-localexec-skill-grants-2`, `req-dev-localexec-skill-grants-3`, `req-dev-localexec-skill-grants-4`, `req-dev-localexec-skill-grants-5`, `req-dev-localexec-skill-grants-6`, `req-dev-localexec-skill-grants-7`, `req-dev-localexec-skill-grants-8`, `req-dev-localexec-skill-grants-9` |
