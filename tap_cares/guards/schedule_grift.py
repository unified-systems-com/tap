"""Configuration seeds and schedule targets, checked at authoring time — `req-tap-cares-runconfig-seed-guard`.

Formerly the schedule-target integrity guard of `req-tap-cares-collector-model-10`, which checked
that every `SCHEDULED_TARGET` grift edge hardcoded a registered collector's derived id. A schedule
now targets a run configuration (req-tap-cares-runconfig-selection-1), so the guard checks what
the seeds say instead (`tap_cares.seed_guard`): every schedule target is a seeded configuration
that configures a registered collector or action (never an emitter), every seeded `CONFIGURES`
names its collector, emitter or action by natural key, and each not-configurable one has exactly one
seeded configuration (req-tap-cares-runconfig-action-4, req-tap-cares-action-schedule-3). Boot
preflight runs the same check over a profile's seeds before any grid write.
"""

from __future__ import annotations

from tap.guards.base import Guard


class ScheduleGriftTargetsGuard(Guard):
    slug = "schedule-grift-targets"
    map_row = "Configuration seeds and schedule targets"
    rid = "req-tap-cares-runconfig-seed-guard"
    description = (
        "Plugin bundles seed run configurations and schedules that target them. A schedule whose target is not "
        "a seeded configuration of a collector or an action, a seed that names its collector, emitter or action "
        "by anything but natural key, or a not-configurable one without exactly one seeded configuration breaks "
        "a fresh boot. This fails those at authoring time, over every installed plugin's bundles."
    )

    def check(self) -> None:
        from tap_cares.seed_guard import seed_problems
        from tap_plugins.seeding import all_tap_plugins

        problems = seed_problems(all_tap_plugins())
        assert not problems, "Configuration seed problem(s) (req-tap-cares-runconfig-seed-guard):\n" + "\n".join(  # nosec B101
            f"  {p}" for p in problems
        )
