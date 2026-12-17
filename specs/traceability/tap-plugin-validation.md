<!-- GENERATED TRACEABILITY FRAGMENT — manage.py guards --sync-accounting / --sync-evidence; do not hand-edit -->

# `tap_plugins/specs/spec-tap-plugin-validation.md`

| Bucket | Count |
| --- | ---: |
| mapped | 21 |
| unbuilt | 1 |
| 0-ACID (payable) | 0 |

## Evidence

| Requirement | Declared | Derived | Implementation | Verified by |
| --- | --- | --- | --- | --- |
| `req-tap-plugin-edge-naming` | Implemented | Verified | `_check_edge_naming` | `req-tap-plugin-edge-naming-5` |
| `req-tap-plugin-validate-cli` | Implemented | Implemented | `main` | — |
| `req-tap-plugin-validate-codepaths` | Implemented | Verified | `_check_manifest_parse` | `req-tap-plugin-validate-codepaths-4`, `req-tap-plugin-validate-codepaths-5` |
| `req-tap-plugin-validate-compat` | Implemented | Verified | `_check_requires_tap` | `req-tap-plugin-validate-compat-1`, `req-tap-plugin-validate-compat-2`, `req-tap-plugin-validate-compat-3` |
| `req-tap-plugin-validate-deps` | Implemented | Implemented | `_check_declared_dependencies` | — |
| `req-tap-plugin-validate-exit` | Implemented | Implemented | `main` | — |
| `req-tap-plugin-validate-help` | Implemented | Implemented | `_build_parser` | — |
| `req-tap-plugin-validate-home` | Implemented | Implemented | `<module>` | — |
| `req-tap-plugin-validate-identity` | Implemented | Implemented | `_check_identity_coherence` | — |
| `req-tap-plugin-validate-levels` | Implemented | Implemented | `validate_plugin` | — |
| `req-tap-plugin-validate-loads` | Implemented | Implemented | `_run_loads_checks` | — |
| `req-tap-plugin-validate-mgmt` | Implemented | Implemented | `<module>` | — |
| `req-tap-plugin-validate-output` | Implemented | Implemented | `ValidationResult` | — |
| `req-tap-plugin-validate-pins` | In Development | Verified | `core_locked_versions`, `requirement_pin_problem`, `first_party_source_problem`, `_check_dependency_pins` | `req-tap-plugin-validate-pins-1`, `req-tap-plugin-validate-pins-2`, `req-tap-plugin-validate-pins-3`, `req-tap-plugin-validate-pins-4`, `req-tap-plugin-validate-pins-5`, `req-tap-plugin-validate-pins-6`, `req-tap-plugin-validate-pins-7`, `req-tap-plugin-validate-pins-8` |
| `req-tap-plugin-validate-repo` | In Development | Implemented | `run_repo_checks` | — |
| `req-tap-plugin-validate-runs` | Implemented | Verified | `_run_runs_checks` | `req-tap-plugin-validate-runs-5` |
| `req-tap-plugin-validate-scan-manifest` | Partially Implemented | Verified | `_check_scan_manifest` | `req-tap-plugin-validate-scan-manifest-1`, `req-tap-plugin-validate-scan-manifest-2`, `req-tap-plugin-validate-scan-manifest-3` |
| `req-tap-plugin-validate-schema` | Implemented | Implemented | `ValidationResult.to_json` | — |
| `req-tap-plugin-validate-scope` | Implemented | Implemented | `validate_plugin` | — |
| `req-tap-plugin-validate-strict` | Implemented | Implemented | `validate_plugin` | — |
| `req-tap-plugin-validate-version` | Implemented | Verified | `_check_plugin_version_form` | `req-tap-plugin-validate-version-1`, `req-tap-plugin-validate-version-2`, `req-tap-plugin-validate-version-3`, `req-tap-plugin-validate-version-4` |
