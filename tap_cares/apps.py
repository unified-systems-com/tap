"""tap_cares application configuration."""

from typing import Any

from django.apps import AppConfig


class TapCaresConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "tap_cares"
    verbose_name = "TAP Cares"

    # The edge types tap_cares writes, as definitions (same format as TapWebConfig.edge_types;
    # processed by register_edge_types_from_list() on startup). Each declares its identity
    # (req-grid-edge-identity-declaration). The three lifecycle edges are keyless: each records
    # something this grid did once, its target minted in the same code path as the edge, so
    # there is no source relationship to find again. SCHEDULED_TARGET is a standing,
    # operator-declared relationship and a plain key. The three lifecycle edges are also
    # internal-only (req-grid-edge-internal): bookkeeping this subsystem writes about itself, which
    # the generic edge verbs and GRIFT refuse; SCHEDULED_TARGET stays public because schedules are
    # authored in GRIFT.
    edge_types: list[dict[str, Any]] = [
        {
            "slug": "HAS_COLLECTION_JOB",
            "at_most_one_live_per_source": False,
            "internal_only": True,
            "sources": [{"type": "collector"}],
            "targets": [{"type": "collection_job"}],
            "identity": {
                "keyless": {
                    "reason": (
                        "One edge per collection run, written by run_collection beside the job it creates; "
                        "it records an act of this grid, not an observed relationship."
                    )
                }
            },
        },
        {
            # Emitter edges (req-tap-cares-v0-emitter-2): the collector twins, internal-only and keyless.
            "slug": "HAS_EMISSION_JOB",
            "at_most_one_live_per_source": False,
            "internal_only": True,
            "sources": [{"type": "emitter"}],
            "targets": [{"type": "emission_job"}],
            "identity": {
                "keyless": {
                    "reason": (
                        "One edge per emission run, written by run_emission beside the job it creates; it "
                        "records an act of this grid, not an observed relationship."
                    )
                }
            },
        },
        {
            "slug": "TRIGGERED_EMISSION",
            "at_most_one_live_per_source": False,
            "internal_only": True,
            "sources": [{"type": "schedule_fire"}],
            "targets": [{"type": "emission_job"}],
            "identity": {
                "keyless": {
                    "reason": (
                        "One edge per fire that starts an emission, written when the job is created; it "
                        "records an act of this grid, not an observed relationship."
                    )
                }
            },
        },
        {
            # Action edges (req-tap-cares-action-job): the emitter twins, internal-only and keyless.
            "slug": "HAS_ACTION_JOB",
            "at_most_one_live_per_source": False,
            "internal_only": True,
            "sources": [{"type": "action"}],
            "targets": [{"type": "action_job"}],
            "identity": {
                "keyless": {
                    "reason": (
                        "One edge per action run, written by run_action beside the job it creates; it "
                        "records an act of this grid, not an observed relationship."
                    )
                }
            },
        },
        {
            "slug": "TRIGGERED_ACTION",
            "at_most_one_live_per_source": False,
            "internal_only": True,
            "sources": [{"type": "schedule_fire"}],
            "targets": [{"type": "action_job"}],
            "identity": {
                "keyless": {
                    "reason": (
                        "One edge per fire that starts an action run, written when the job is created; it "
                        "records an act of this grid, not an observed relationship."
                    )
                }
            },
        },
        {
            # The workflow twin of TRIGGERED_ACTION (req-tap-cares-workflow-schedule): internal-only and
            # keyless, written by the scheduler in the fire's own batch.
            "slug": "TRIGGERED_WORKFLOW",
            "at_most_one_live_per_source": False,
            "internal_only": True,
            "sources": [{"type": "schedule_fire"}],
            "targets": [{"type": "workflow_job"}],
            "identity": {
                "keyless": {
                    "reason": (
                        "One edge per fire that starts a workflow run, written when the job is created; it "
                        "records an act of this grid, not an observed relationship."
                    )
                }
            },
        },
        {
            # An opt-in reception job's lifecycle edge (req-tap-cares-receiver-record): internal-only and
            # keyless, written as the shared receiver actor on the reception's own lifecycle batch.
            "slug": "HAS_RECEPTION_JOB",
            "at_most_one_live_per_source": False,
            "internal_only": True,
            "sources": [{"type": "receiver"}],
            "targets": [{"type": "reception_job"}],
            "identity": {
                "keyless": {
                    "reason": (
                        "One edge per receiver request that wrote to the grid, written beside the job its "
                        "first submission opens; it records an act of this grid, not an observed relationship."
                    )
                }
            },
        },
        {
            # Written only when the emitter asks (ctx.link_payload_source): what it sent was made
            # from this node. Never required.
            "slug": "EMITTED_PAYLOAD",
            "at_most_one_live_per_source": False,
            "internal_only": True,
            "sources": [{"type": "emission_job"}],
            "identity": {
                "keyless": {
                    "reason": (
                        "One edge per payload source an emission names; it records what this grid sent "
                        "from, not an observed relationship."
                    )
                }
            },
        },
        {
            # req-tap-cares-runconfig-edge: every RunConfiguration has exactly one, to the component
            # it configures, written at creation and never retargeted (checked at batch close by
            # tap_cares.run_configuration_consistency). Public: a plugin's not-configurable seed writes
            # it in GRIFT through the component's natural key. A collector or an emitter
            # (req-tap-cares-v0-emitter). Version 2: or an action (req-tap-cares-runconfig-action).
            # Version 3: or a receiver (req-tap-cares-receiver-amendments, -activation).
            # Version 4: or a workflow (req-tap-cares-workflow-node, Q500).
            "slug": "CONFIGURES",
            "at_most_one_live_per_source": False,
            "version": 4,
            "sources": [{"type": "run_configuration"}],
            "targets": [
                {"type": "collector"},
                {"type": "emitter"},
                {"type": "action"},
                {"type": "receiver"},
                {"type": "workflow"},
            ],
            "identity": {"discriminators": []},
        },
        {
            # Scheduler edges — req-tap-cares-scheduler-edges. A schedule targets one run
            # configuration, never a collector (req-tap-cares-runconfig-selection-1): the scheduler
            # runs the component the configuration CONFIGURES, with it.
            "slug": "SCHEDULED_TARGET",
            "at_most_one_live_per_source": False,
            "version": 2,
            "sources": [{"type": "schedule"}],
            "targets": [{"type": "run_configuration"}],
            "identity": {"discriminators": []},
        },
        {
            "slug": "HAS_FIRED",
            "at_most_one_live_per_source": False,
            "internal_only": True,
            "sources": [{"type": "schedule"}],
            "targets": [{"type": "schedule_fire"}],
            "identity": {
                "keyless": {
                    "reason": (
                        "One edge per scheduler fire, written with the fire it records; it is the "
                        "fire history of this grid, not an observed relationship."
                    )
                }
            },
        },
        {
            "slug": "TRIGGERED_JOB",
            "at_most_one_live_per_source": False,
            "internal_only": True,
            "sources": [{"type": "schedule_fire"}],
            "targets": [{"type": "collection_job"}],
            "identity": {
                "keyless": {
                    "reason": (
                        "One edge per fire that starts a run, written when the job is created; it "
                        "records an act of this grid, not an observed relationship."
                    )
                }
            },
        },
    ]

    def ready(self) -> None:
        # Load runtime secrets from the configured mount root into
        # secret_registry. No-op when the root is missing or empty; fails
        # loud on malformed files or duplicate `scope:key` so an operator
        # notices before any capability runs.
        # See tap_cares/specs/spec-tap-cares-secrets.md.
        from django.conf import settings

        from tap import secrets_root
        from tap_cares.secrets.loader import load_secrets

        # The second root is where this installation keeps what it minted (req-tap-bake-minted-secrets).
        minted = secrets_root.minted()
        load_secrets(settings.TAP_SECRETS_ROOT, extra_roots=(minted,) if minted else ())

        # Register the secret-load system check. Importing only registers the
        # check function; it reads secret_load_report (populated just above)
        # when it runs under `manage.py check` / `runserver` — no DB access
        # here, so this is ready()-safe. See tap_cares/checks.py.
        # Only an owner job names itself as its owner (req-tap-cares-run-node-5,
        # req-tap-cares-run-collection-job-1): checked before every run row is written.
        from tap_cares import checks  # noqa: F401
        from tap_cares.runs import connect_run_checks

        # The conclusion and the report are written in the close, in the allowed combinations only
        # (req-tap-cares-run-conclusion-1, req-tap-cares-run-report-1). Both checks are connected
        # to the run types and to no other model (req-grid-service-batch-setbased-21).
        connect_run_checks()

        # The batch metadata keys that are core's statement about a run are reserved with the grid,
        # which then refuses them in a caller context's `batch_metadata` outside this app's own
        # scope (req-grid-service-batch-caller-metadata, req-tap-cares-action-context-6).
        from tap_cares.run_record import BATCH_KEYS_OWNER, RESERVED_BATCH_KEYS
        from tap_grid.caller_context import reserve_batch_metadata_keys

        reserve_batch_metadata_keys(BATCH_KEYS_OWNER, RESERVED_BATCH_KEYS)
        from tap_cares.health import probe_instance_agreement, probe_secrets

        # Register the secrets health probe from tap_cares's own boundary so the
        # dependency runs tap_cares -> tap_health (not core importing up into
        # tap_cares). See tap_cares/health.py and spec-tap-health-v0.md.
        from tap_health.registry import register_health_probe
        from tap_health.selection import READINESS

        # Readiness only: missing/malformed secret material is not fixed by a
        # restart. `critical=True` with the probe choosing its own status — it
        # reports `unhealthy` for a required-for-boot failure and `degraded`
        # otherwise (req-tap-health-probes-6).
        register_health_probe("secrets", probe_secrets, sets=(READINESS,), group="tap_cares", critical=True)
        # Envelopes naming one instance must agree (owner ruling IR5); only their own runs are refused.
        register_health_probe(
            "secrets.instance_agreement", probe_instance_agreement, sets=(READINESS,), group="tap_cares", critical=False
        )

        # Register tap_cares-owned edge types. Plugins use the manifest path
        # (tap-plugin.toml + edges/*.edge.json); first-party apps declare an
        # `edge_types` class attribute (above) and register it through the same registries.
        from tap_plugins.base import register_edge_types_from_list

        register_edge_types_from_list(self.edge_types)

        # Cross-row rules of run configurations (req-tap-cares-runconfig-edge, -validation,
        # -not-configurable), checked in write_batch's pre-commit consistency phase so every
        # write path is held to them: the CRUD API, the editor, GRIFT and boot.
        from tap_cares.run_configuration_consistency import check_run_configurations
        from tap_cares.schedule_consistency import check_schedule_writes
        from tap_grid.batch_consistency import register_batch_check

        register_batch_check("tap_cares.run_configuration", check_run_configurations)
        register_batch_check("tap_cares.schedules", check_schedule_writes)
        from tap_cares.instance_identity import check_acknowledgement_writes

        register_batch_check("tap_cares.instance_acknowledgement", check_acknowledgement_writes)

        # The one typed editor for every component's run configurations, drawn from its
        # CONFIG_SCHEMA (req-tap-cares-runconfig-web-2). tap_cares owns the type, so it registers
        # its editor, as a plugin registers editors for its own types.
        from tap_cares.config_form import RunConfigurationEditorDescriptor
        from tap_web.registry import register_editor

        register_editor(RunConfigurationEditorDescriptor())

        # Import the Steady Queue task module so its @recurring scheduler
        # tick is registered with steady_queue at startup. Steady Queue's
        # Configuration.RecurringTask.discover() picks up @recurring
        # callsites from imported modules; importing here makes the
        # scheduler tick discoverable in every process (web and supervisor).
        #
        # Guarded on backend: under tests we configure ImmediateBackend
        # (tap/test_settings.py), where @task() returns a plain Django Task
        # that lacks the .serialize() method steady_queue's @recurring
        # wrapper expects. Skipping the import there avoids an import-time
        # AttributeError and is correct anyway — tests don't run the
        # steady_queue supervisor, so a recurring task registration would
        # have no effect.
        from django.conf import settings

        backend_path = settings.TASKS.get("default", {}).get("BACKEND", "")
        if backend_path == "steady_queue.backend.SteadyQueueBackend":
            from tap_cares import task_backend  # noqa: F401
