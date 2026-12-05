"""tap_health application configuration."""

from __future__ import annotations

from django.apps import AppConfig


class TapHealthConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "tap_health"
    verbose_name = "TAP Health"

    def ready(self) -> None:
        # Register the core (platform) probes. Registration only appends a
        # callable to the registry — no DB access — so this is ready()-safe;
        # each probe body runs later, at run_health() time.
        from tap_health.probes import (
            probe_cache,
            probe_db,
            probe_http_api,
            probe_http_web,
            probe_migrations,
            probe_queue,
        )
        from tap_health.registry import register_health_probe
        from tap_health.selection import READINESS

        # Every core probe checks a DEPENDENCY, and no dependency failure is fixed
        # by restarting this process — so none of them join `liveness`, which would
        # turn a database outage into a restart loop (req-tap-health-selection).
        register_health_probe("db", probe_db, sets=(READINESS,), group="core", critical=True)
        register_health_probe("cache", probe_cache, sets=(READINESS,), group="core", critical=True)
        # Critical: the DB can be reachable while migrate is mid-flight (createcachetable
        # precedes migrate), so this is what stops a readiness consumer from acting on a
        # half-applied schema — the plugin-loading flake's real root.
        register_health_probe("migrations", probe_migrations, sets=(READINESS,), group="core", critical=True)
        # In readiness but NOT critical: a missing queue table is reported (never
        # hidden) without failing a gate — set membership and criticality are
        # independent axes.
        register_health_probe("queue", probe_queue, sets=(READINESS,), group="core", critical=False)

        # Serving probes: the only probes that prove the SERVER answers, rather than
        # that this process can reach its backends. Readiness-only and critical — a
        # spawn or CI gate that goes green while the web/api is dead is the gap they
        # close — but never liveness: a wedged HTTP stack must not restart a container
        # whose dependency is what actually broke (req-tap-health-selection).
        register_health_probe("http.web", probe_http_web, sets=(READINESS,), group="core", critical=True)
        register_health_probe("http.api", probe_http_api, sets=(READINESS,), group="core", critical=True)

        # Register the boot-time provisioning system check. Importing only
        # registers the check function; the DB access happens later when the
        # check runs under `migrate` / `check --database`. See tap_health/checks.py.
        #
        # The health.report agent tool, declared in this app and registered by it
        # (req-tap-health-agent-tool; app-declared tools, owner ruling 2026-12-04, Q44).
        # tap_health is ordered before tap_ai, so this registration is queued until tap_ai's
        # registry is ready; either order lands the same tool. No DB access.
        from tap_ai import registry as agent_tool_registry
        from tap_health import checks  # noqa: F401
        from tap_health.agent_tools import TOOLS

        for tool in TOOLS:
            agent_tool_registry.register(tool, app=self)
