<!-- GENERATED TRACEABILITY FRAGMENT — manage.py guards --sync-accounting / --sync-evidence; do not hand-edit -->

# `specs/spec-dev-multisession.md`

| Bucket | Count |
| --- | ---: |
| mapped | 6 |
| excluded | 9 |
| unbuilt | 4 |
| unaccounted | 1 |
| 0-ACID (payable) | 0 |

## Exclusions

Reasons verbatim from each `Trace:` line; ⚠ marks zero-ACID exempt.

| RID | Category | 0-ACID | Reason |
| --- | --- | :---: | --- |
| `req-dev-multisession-admin-bootstrap` | non-python |  | scripts/spawn-session.sh |
| `req-dev-multisession-ci-gate` | non-python |  | .github/workflows/product-lines.yml |
| `req-dev-multisession-compose-parameterized` | non-python |  | docker-compose.yml |
| `req-dev-multisession-env-cascade` | non-python |  | scripts/dc |
| `req-dev-multisession-port-registry` | non-python | ⚠ | scripts/spawn-session.sh |
| `req-dev-multisession-promote-all-script` | non-python |  | scripts/promote-all-sessions.sh |
| `req-dev-multisession-promote-script` | non-python |  | scripts/promote-to-main.sh |
| `req-dev-multisession-push-workflow` | process |  | the branch-and-promote discipline developers follow; scripts automate steps, the rule is the requirement |
| `req-dev-multisession-spawn-script` | non-python |  | scripts/spawn-session.sh |

## Evidence

| Requirement | Declared | Derived | Implementation | Verified by |
| --- | --- | --- | --- | --- |
| `req-dev-multisession-bind-loopback` | Proposed | Tested | — | `req-dev-multisession-bind-loopback-1`, `req-dev-multisession-bind-loopback-2` |
| `req-dev-multisession-container-engine` | Implemented | Tested | — | `req-dev-multisession-container-engine-1`, `req-dev-multisession-container-engine-10`, `req-dev-multisession-container-engine-2`, `req-dev-multisession-container-engine-3`, `req-dev-multisession-container-engine-4`, `req-dev-multisession-container-engine-5`, `req-dev-multisession-container-engine-6`, `req-dev-multisession-container-engine-7`, `req-dev-multisession-container-engine-8`, `req-dev-multisession-container-engine-9` |
| `req-dev-multisession-host-readiness` | Implemented | Tested | — | `req-dev-multisession-host-readiness-5` |
| `req-dev-multisession-pr-open-redirect` | Implemented | Tested | — | `req-dev-multisession-pr-open-redirect-1`, `req-dev-multisession-pr-open-redirect-2`, `req-dev-multisession-pr-open-redirect-3`, `req-dev-multisession-pr-open-redirect-4`, `req-dev-multisession-pr-open-redirect-5`, `req-dev-multisession-pr-open-redirect-6` |
| `req-dev-multisession-session-author-scope` | Implemented | Tested | — | `req-dev-multisession-session-author-scope-1`, `req-dev-multisession-session-author-scope-2`, `req-dev-multisession-session-author-scope-3` |
| `req-dev-multisession-volumes-one-image` | Implemented | Tested | — | `req-dev-multisession-volumes-one-image-1`, `req-dev-multisession-volumes-one-image-2`, `req-dev-multisession-volumes-one-image-3`, `req-dev-multisession-volumes-one-image-4`, `req-dev-multisession-volumes-one-image-5`, `req-dev-multisession-volumes-one-image-6`, `req-dev-multisession-volumes-one-image-7` |
