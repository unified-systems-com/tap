"""Receivers became tap_api routes (ruling l1, unified-systems-com/tap#1766): the columns dropped.

The last of three, after ``0018_receivers_become_routes_versions`` carried the stored rows: the columns
the new versions have no place for are dropped, and ``Receiver.api_label`` becomes the node's unique
natural key.
"""

from django.db import migrations, models

from tap.migration_transforms import Drop, Transform

_RUN_CONFIGURATION_DROPS = (
    "activated_dependencies",
    "activated_dependencies_digest",
    "activated_history_id",
    "activated_receiver_version",
    "activated_secret_ref",
    "activated_source_hash",
    "activated_tools_digest",
    "activated_version",
    "desired_state",
    "receiver_limits",
)
_RECEIVER_DROPS = (
    "actor_username",
    "authenticator",
    "health_checked_at",
    "health_reason",
    "last_self_test",
    "observed_health",
    "pending_changes",
    "pending_reload",
    "protocol",
    "protocol_config",
    "receiver_registry",
    "receiver_version",
    "role",
)
_RECEPTION_JOB_DROPS = (
    "delegator",
    "external_principal",
    "plugin_commit",
    "plugin_release",
    "plugin_slug",
    "principal_kind",
    "receiver_registry",
    "receiver_version",
    "run_configuration_history_id",
    "run_configuration_id",
    "run_configuration_version",
    "source_hash",
)


class Migration(migrations.Migration):
    dependencies = [
        ("tap_cares", "0018_receivers_become_routes_versions"),
    ]

    # Each drop is declared on the live table and on its history table, so the upgrade harness checks
    # it rather than failing it (req-boot-upgrade-parity-8, Q121a; the 0004_run_report pattern).
    tap_transforms = (
        *(
            Drop(
                table=table,
                columns=_RUN_CONFIGURATION_DROPS,
                reason="receiver limits, desired state and the activation binding are gone with receiver activation (l1)",
            )
            for table in ("tap_cares_run_configuration", "tap_cares_historicalrunconfiguration")
        ),
        *(
            Drop(
                table=table,
                columns=_RECEIVER_DROPS,
                reason="a receiver's protocol, authenticator, code identity and observed health are gone (l1)",
            )
            for table in ("tap_cares_receiver", "tap_cares_historicalreceiver")
        ),
        *(
            Drop(
                table=table,
                columns=_RECEPTION_JOB_DROPS,
                reason="a reception names its route and credential, not receiver code or a bound configuration (l1)",
            )
            for table in ("tap_cares_reception_job", "tap_cares_historicalreceptionjob")
        ),
        # The receiver's natural key moves from `receiver_registry` to `api_label`, so post_migrate
        # re-records its recipe: a new fingerprint and a new sync time on that one row.
        Transform(
            table="tap_natural_key_recipe",
            columns=("fingerprint", "synced_at"),
            reason="receiver's natural key becomes api_label (l1), so its recorded recipe is re-fingerprinted",
        ),
    )

    operations = [
        migrations.RemoveField(model_name="runconfiguration", name="activated_dependencies"),
        migrations.RemoveField(model_name="runconfiguration", name="activated_dependencies_digest"),
        migrations.RemoveField(model_name="runconfiguration", name="activated_history_id"),
        migrations.RemoveField(model_name="runconfiguration", name="activated_receiver_version"),
        migrations.RemoveField(model_name="runconfiguration", name="activated_secret_ref"),
        migrations.RemoveField(model_name="runconfiguration", name="activated_source_hash"),
        migrations.RemoveField(model_name="runconfiguration", name="activated_tools_digest"),
        migrations.RemoveField(model_name="runconfiguration", name="activated_version"),
        migrations.RemoveField(model_name="runconfiguration", name="desired_state"),
        migrations.RemoveField(model_name="runconfiguration", name="receiver_limits"),
        migrations.RemoveField(model_name="historicalrunconfiguration", name="activated_dependencies"),
        migrations.RemoveField(model_name="historicalrunconfiguration", name="activated_dependencies_digest"),
        migrations.RemoveField(model_name="historicalrunconfiguration", name="activated_history_id"),
        migrations.RemoveField(model_name="historicalrunconfiguration", name="activated_receiver_version"),
        migrations.RemoveField(model_name="historicalrunconfiguration", name="activated_secret_ref"),
        migrations.RemoveField(model_name="historicalrunconfiguration", name="activated_source_hash"),
        migrations.RemoveField(model_name="historicalrunconfiguration", name="activated_tools_digest"),
        migrations.RemoveField(model_name="historicalrunconfiguration", name="activated_version"),
        migrations.RemoveField(model_name="historicalrunconfiguration", name="desired_state"),
        migrations.RemoveField(model_name="historicalrunconfiguration", name="receiver_limits"),
        migrations.RemoveField(model_name="receiver", name="actor_username"),
        migrations.RemoveField(model_name="receiver", name="authenticator"),
        migrations.RemoveField(model_name="receiver", name="health_checked_at"),
        migrations.RemoveField(model_name="receiver", name="health_reason"),
        migrations.RemoveField(model_name="receiver", name="last_self_test"),
        migrations.RemoveField(model_name="receiver", name="observed_health"),
        migrations.RemoveField(model_name="receiver", name="pending_changes"),
        migrations.RemoveField(model_name="receiver", name="pending_reload"),
        migrations.RemoveField(model_name="receiver", name="protocol"),
        migrations.RemoveField(model_name="receiver", name="protocol_config"),
        migrations.RemoveField(model_name="receiver", name="receiver_registry"),
        migrations.RemoveField(model_name="receiver", name="receiver_version"),
        migrations.RemoveField(model_name="receiver", name="role"),
        migrations.RemoveField(model_name="historicalreceiver", name="actor_username"),
        migrations.RemoveField(model_name="historicalreceiver", name="authenticator"),
        migrations.RemoveField(model_name="historicalreceiver", name="health_checked_at"),
        migrations.RemoveField(model_name="historicalreceiver", name="health_reason"),
        migrations.RemoveField(model_name="historicalreceiver", name="last_self_test"),
        migrations.RemoveField(model_name="historicalreceiver", name="observed_health"),
        migrations.RemoveField(model_name="historicalreceiver", name="pending_changes"),
        migrations.RemoveField(model_name="historicalreceiver", name="pending_reload"),
        migrations.RemoveField(model_name="historicalreceiver", name="protocol"),
        migrations.RemoveField(model_name="historicalreceiver", name="protocol_config"),
        migrations.RemoveField(model_name="historicalreceiver", name="receiver_registry"),
        migrations.RemoveField(model_name="historicalreceiver", name="receiver_version"),
        migrations.RemoveField(model_name="historicalreceiver", name="role"),
        migrations.RemoveField(model_name="receptionjob", name="delegator"),
        migrations.RemoveField(model_name="receptionjob", name="external_principal"),
        migrations.RemoveField(model_name="receptionjob", name="plugin_commit"),
        migrations.RemoveField(model_name="receptionjob", name="plugin_release"),
        migrations.RemoveField(model_name="receptionjob", name="plugin_slug"),
        migrations.RemoveField(model_name="receptionjob", name="principal_kind"),
        migrations.RemoveField(model_name="receptionjob", name="receiver_registry"),
        migrations.RemoveField(model_name="receptionjob", name="receiver_version"),
        migrations.RemoveField(model_name="receptionjob", name="run_configuration_history_id"),
        migrations.RemoveField(model_name="receptionjob", name="run_configuration_id"),
        migrations.RemoveField(model_name="receptionjob", name="run_configuration_version"),
        migrations.RemoveField(model_name="receptionjob", name="source_hash"),
        migrations.RemoveField(model_name="historicalreceptionjob", name="delegator"),
        migrations.RemoveField(model_name="historicalreceptionjob", name="external_principal"),
        migrations.RemoveField(model_name="historicalreceptionjob", name="plugin_commit"),
        migrations.RemoveField(model_name="historicalreceptionjob", name="plugin_release"),
        migrations.RemoveField(model_name="historicalreceptionjob", name="plugin_slug"),
        migrations.RemoveField(model_name="historicalreceptionjob", name="principal_kind"),
        migrations.RemoveField(model_name="historicalreceptionjob", name="receiver_registry"),
        migrations.RemoveField(model_name="historicalreceptionjob", name="receiver_version"),
        migrations.RemoveField(model_name="historicalreceptionjob", name="run_configuration_history_id"),
        migrations.RemoveField(model_name="historicalreceptionjob", name="run_configuration_id"),
        migrations.RemoveField(model_name="historicalreceptionjob", name="run_configuration_version"),
        migrations.RemoveField(model_name="historicalreceptionjob", name="source_hash"),
        migrations.AlterField(
            model_name="receiver", name="api_label", field=models.CharField(max_length=100, unique=True)
        ),
        migrations.AlterField(
            model_name="historicalreceiver", name="api_label", field=models.CharField(db_index=True, max_length=100)
        ),
        migrations.AlterField(
            model_name="receptionjob", name="api_label", field=models.CharField(db_index=True, max_length=100)
        ),
        migrations.AlterField(
            model_name="historicalreceptionjob",
            name="api_label",
            field=models.CharField(db_index=True, max_length=100),
        ),
        migrations.AlterField(model_name="receptionjob", name="credential_kind", field=models.CharField(max_length=32)),
        migrations.AlterField(
            model_name="historicalreceptionjob", name="credential_kind", field=models.CharField(max_length=32)
        ),
    ]
