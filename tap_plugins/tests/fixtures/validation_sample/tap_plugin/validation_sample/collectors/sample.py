"""SampleCollector — a no-op collector for the validation_sample fixture.

validate_plugin's `runs` level never invokes collectors (it only exercises
create_node / create_edge / grift_import), so this collector deliberately does
nothing and writes no grid state. It exists solely so the fixture is a faithful,
complete plugin that declares one collector like a real one would.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from tap_cares import NOT_CONFIGURABLE
from tap_cares.collectors import CollectorBase

if TYPE_CHECKING:
    from tap_cares.run_context import CollectionContext


class SampleCollector(CollectorBase):
    """Emit nothing; touch no grid state."""

    # Nothing to configure; its one configuration ships in grift/run_configuration.grift.json
    # (req-tap-cares-runconfig-not-configurable-1).
    RUN_CONFIGURATION = NOT_CONFIGURABLE
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = False
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = False

    def run(self, ctx: CollectionContext) -> None:
        # It reads nothing, and says so: no scopes, and no listing surfaces (req-tap-cares-run-conclusion-2).
        ctx.report.declare_no_scopes()
        ctx.report.set_summary("validation_sample no-op collector: nothing to collect.")
