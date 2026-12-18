<!-- GENERATED TRACEABILITY FRAGMENT — manage.py guards --sync-accounting / --sync-evidence; do not hand-edit -->

# `tap_auth/specs/spec-tap-auth-v0.md`

| Bucket | Count |
| --- | ---: |
| mapped | 8 |
| unbuilt | 11 |
| unaccounted | 6 |
| 0-ACID (payable) | 0 |

## Evidence

| Requirement | Declared | Derived | Implementation | Verified by |
| --- | --- | --- | --- | --- |
| `req-tap-auth-allauth-surface` | Implemented | Tested | — | `req-tap-auth-allauth-surface-1`, `req-tap-auth-allauth-surface-2`, `req-tap-auth-allauth-surface-3`, `req-tap-auth-allauth-surface-4`, `req-tap-auth-allauth-surface-5`, `req-tap-auth-allauth-surface-6` |
| `req-tap-auth-django-admin` | Implemented | Verified | `admin_urlpatterns` | `req-tap-auth-django-admin-1`, `req-tap-auth-django-admin-2`, `req-tap-auth-django-admin-3`, `req-tap-auth-django-admin-4`, `req-tap-auth-django-admin-5`, `req-tap-auth-django-admin-6` |
| `req-tap-auth-github-device-flow` | Proposed | Tested | — | `req-tap-auth-github-device-flow-1`, `req-tap-auth-github-device-flow-2`, `req-tap-auth-github-device-flow-3`, `req-tap-auth-github-device-flow-4` |
| `req-tap-auth-github-oauth` | Implemented | Tested | — | `req-tap-auth-github-oauth-1`, `req-tap-auth-github-oauth-2`, `req-tap-auth-github-oauth-3`, `req-tap-auth-github-oauth-4`, `req-tap-auth-github-oauth-5`, `req-tap-auth-github-oauth-6`, `req-tap-auth-github-oauth-7`, `req-tap-auth-github-oauth-8`, `req-tap-auth-github-oauth-9` |
| `req-tap-auth-google-oidc` | Implemented | Verified | `OpenIdConnectProvider` | `req-tap-auth-google-oidc-10`, `req-tap-auth-google-oidc-11`, `req-tap-auth-google-oidc-12`, `req-tap-auth-google-oidc-13` |
| `req-tap-auth-idp-groups` | Implemented | Verified | `TapSocialAccountAdapter._reconcile_group_roles` | `req-tap-auth-idp-groups-1`, `req-tap-auth-idp-groups-2`, `req-tap-auth-idp-groups-3`, `req-tap-auth-idp-groups-4`, `req-tap-auth-idp-groups-5`, `req-tap-auth-idp-groups-6`, `req-tap-auth-idp-groups-7`, `req-tap-auth-idp-groups-8` |
| `req-tap-auth-policy` | Proposed | Tested | — | `req-tap-auth-policy-6` |
| `req-tap-auth-providers` | Implemented | Tested | — | `req-tap-auth-providers-6` |
