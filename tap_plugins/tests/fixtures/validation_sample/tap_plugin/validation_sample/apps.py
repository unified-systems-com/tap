"""validation_sample plugin AppConfig.

Mirrors the grid_fixtures pattern: subclass TapPluginConfig (which reads label /
verbose_name from tap-plugin.toml) and register the plugin's one collector, one emitter and
one action in ready(). ``name`` is auto-derived from the module path (tap_plugin.validation_sample).
"""

from tap_plugins.base import TapPluginConfig


class ValidationSampleConfig(TapPluginConfig):
    def ready(self) -> None:
        super().ready()

        # Register the plugin's single no-op collector. Scope is the plugin slug
        # (collector-identity rule). validate_plugin's `runs` level never invokes
        # collectors — it only exercises create_node/create_edge/grift_import — so
        # this registration is purely to make the fixture a faithful, complete
        # plugin (one model + one edge + one collector).
        from tap_plugin.validation_sample.actions.hello import HelloAction
        from tap_plugin.validation_sample.collectors.sample import SampleCollector
        from tap_plugin.validation_sample.emitters.sample import SampleEmitter

        from tap_cares.registry import register_action, register_collector, register_emitter

        register_collector(
            key="sample",
            scope="validation_sample",
            cls=SampleCollector,
            name="Validation sample collector",
            description=(
                "No-op collector for the validate_plugin fixture. Emits nothing and touches no "
                "grid state; exists only so the fixture declares one collector like a real plugin."
            ),
        )
        # One no-op emitter, configurable, which the populated upgrade fixture configures, arms and
        # runs (tap_boot.upgrade_fixture v2). Writes no grid node here (req-tap-plugin-load-v0-ready-readonly).
        register_emitter(
            key="sample_emitter",
            scope="validation_sample",
            cls=SampleEmitter,
            name="Validation sample emitter",
            description="No-op emitter for the validate_plugin fixture and the upgrade fixture. Sends nothing.",
        )
        # The sample action (req-tap-cares-action-sample): configurable, so the plugin seeds no
        # configuration for it and no schedule; a test profile's `configurations` entry brings one up
        # and an operator schedules it. Writes no grid node here (req-tap-cares-action-node-1).
        register_action(
            "hello",
            HelloAction,
            scope="validation_sample",
            name="Validation sample action",
            description=(
                "The sample action and authoring reference: each run writes one greeting stamped with its run "
                "and keeps its configuration's standing greeting current. Reads and writes the grid only."
            ),
        )
        # The sample receiver (req-tap-cares-receiver-sample): registered here, materialized by boot's
        # reconcile, inactive until an operator activates it. Only the test profile installs this plugin.
        from tap_plugin.validation_sample.receivers.sample import SampleReceiver

        from tap_cares.receivers.registry import register_receiver

        register_receiver(
            "sample_receiver",
            SampleReceiver,
            scope="validation_sample",
            name="Validation sample receiver",
            description=(
                "The sample receiver: a POST signed with an HMAC of its body mints one node holding its message. "
                "Test profile only."
            ),
        )
