"""validation_sample plugin AppConfig.

Mirrors the grid_fixtures pattern: subclass TapPluginConfig (which reads label /
verbose_name from tap-plugin.toml) and register the plugin's one collector, one emitter and
one action in ready(). ``name`` is auto-derived from the module path (tap_plugin.validation_sample).

It also hands tap_api one router, the sample receiver (req-tap-cares-receiver-sample), and declares
what that switched mount needs: its signed-request scheme, its preflight and its settings.
"""

from typing import Any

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

    # -- the sample receiver, a tap_api route (req-tap-cares-receiver-sample; ruling l1, tap#1766) --

    def get_api_router(self) -> Any:
        """The sample receiver's router, mounted at /api/validation_sample/. Imported only when asked."""
        from tap_plugin.validation_sample.api import router

        return router

    def api_signed_request_scheme(self) -> Any:
        """How the sample's signed requests are carried, keyed, bounded and attributed (contract #2, SR1-SR7)."""
        from tap_auth.signed_request import SignedRequestScheme

        return SignedRequestScheme(
            header="X-Sample-Signature",
            prefix="sha256=",
            challenge='HMAC-SHA256 realm="validation_sample", header="X-Sample-Signature"',
            key_secret="validation_sample:sample_receiver",
            key_kind="validation_sample_hmac_key",
            key_field="hmac_key",
            # The test-only sample's body bound (owner ruling 2026-12-06, Q88a).
            max_body_bytes=1024,
            actor="tap_cares.receiver",
        )

    def api_route_preflight(self) -> list[str]:
        """Nothing to check before the route is switched on: it has no settings (req-tap-api-route-switch)."""
        return []

    def api_route_settings(self) -> None:
        """The sample route has no operator settings, so no run configuration (req-tap-api-route-switch-5)."""
        return None
