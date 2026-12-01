"""SampleEmitter — a no-op, configurable emitter for the validation_sample fixture.

It sends nothing. It exists so the fixture plugin carries an emitter like a real one, which the
populated upgrade fixture (``tap_boot.upgrade_fixture``, v2) configures, edits, arms and runs, so
run configurations with history and revision pins, emitters and emission jobs are all in the
database an upgrade must carry (req-boot-upgrade-parity).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, ClassVar

from tap_cares.emitters import NO_SELF_TEST, EmitterBase

CONFIG_SCHEMA = {
    "$id": "https://tap.example/validation_sample/sample_emitter.config.schema.json",
    "type": "object",
    "properties": {"label": {"type": "string", "title": "Label"}},
    "additionalProperties": False,
}


class SampleEmitter(EmitterBase):
    """Send nothing; touch nothing outside its own run record."""

    EMITTER_VERSION: ClassVar[int] = 1
    DEADLINE: ClassVar[timedelta] = timedelta(minutes=5)
    SECRET_KIND: ClassVar[str] = "validation_sample_token"
    SECRET_SCHEMA: ClassVar[str] = "tap_plugin.validation_sample:schemas/sample_token.schema.json"
    SELF_TEST: ClassVar[Any] = NO_SELF_TEST
    CONFIG_SCHEMA: ClassVar[dict[str, Any]] = CONFIG_SCHEMA
    CONFIG_SCHEMA_VERSION: ClassVar[int] = 1
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = False
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = True

    def emit(self, ctx: Any) -> None:
        # It sends to no destination, and says so (req-tap-cares-run-conclusion-2).
        ctx.report.declare_no_scopes()
        ctx.report.set_summary("validation_sample no-op emitter: nothing sent.")
