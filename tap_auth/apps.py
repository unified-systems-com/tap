"""tap_auth Django app configuration.

`tap_auth` is TAP's authentication/authorization management plane and the owner
of the canonical `AUTH_USER_MODEL` (req-tap-auth-app, req-tap-auth-user-model).
It loads before `tap_grid` so the swapped user model is a clean dependency root
for every app's first migration (req-tap-auth-user-model-6).

Spec: tap_auth/specs/spec-tap-auth-v0.md
"""

from django.apps import AppConfig

#: The batch metadata key tap_auth reserves for credential provenance (owner ruling Q13a).
CREDENTIAL_PROVENANCE_KEY = "tap_auth.credential"


class TapAuthConfig(AppConfig):
    """Configuration for the tap_auth app."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "tap_auth"
    verbose_name = "TAP Auth"

    # Top-level URL prefix this app owns (req-tap-auth-app-3/4). Reserved against
    # Page slugs via the registry mechanism in tap_web/reserved.py — declared here
    # so the reservation lives with its owner rather than the project-level list.
    # Routes are not mounted yet (deferred to the allauth phase); the reservation
    # is a forward guard so no Page can occupy /auth before then.
    # ``/.well-known`` and ``/identity`` are the agent authorization server's root routes
    # (tap_auth.root_urls: discovery, jwks, RFC 9728 metadata; the idp.oidc ``identity/o/`` tree).
    # Reserved whether or not the server is enabled, so a Page can never sit where enabling it would
    # mount (spec-tap-auth-agent-oauth-v0).
    reserved_url_prefixes: list[str] = ["/auth", "/.well-known", "/identity"]

    def ready(self) -> None:
        # Register the auth-providers health probe from tap_auth's own boundary
        # so the dependency runs tap_auth -> tap_health (not core importing up
        # into tap_auth). The probe body runs later, so this is ready()-safe (no
        # DB / no settings access here). critical=False: boot already hard-gates
        # critical_for_boot providers, so the probe is the non-blocking runtime
        # view. See tap_auth/health.py and spec-tap-cares-secrets.md
        # (Conditional Validation Lives In Health Probes).
        import tap_auth.signals  # noqa: F401  (registers the IdpGroupGrant provenance handlers)
        # Password sign-in throttling stores no request text with a failed attempt
        # (req-tap-auth-login-throttle-6; tap_auth.login_throttle.drop_request_text).
        from axes.models import AccessAttempt
        from django.db.models.signals import pre_save

        from tap_auth.login_throttle import drop_request_text

        pre_save.connect(
            drop_request_text, sender=AccessAttempt, dispatch_uid="tap_auth.login_throttle.drop_request_text"
        )
        from tap_grid.caller_context import reserve_batch_metadata_keys

        # Credential provenance on every batch a credentialed request creates (owner ruling Q13a).
        reserve_batch_metadata_keys("tap_auth", [CREDENTIAL_PROVENANCE_KEY])
        from tap_auth.health import probe_agent_oauth_signing_key, probe_auth_providers
        from tap_health.registry import register_health_probe
        from tap_health.selection import READINESS

        register_health_probe(
            "auth.providers", probe_auth_providers, sets=(READINESS,), group="tap_auth", critical=False
        )
        # The agent authorization server's signing key, when the server is on (owner ruling Q11a). Not
        # critical: a missing dev key degrades only the agent endpoints, and the probe names the fix.
        register_health_probe(
            "auth.agent_oauth.signing_key",
            probe_agent_oauth_signing_key,
            sets=(READINESS,),
            group="tap_auth",
            critical=False,
        )
