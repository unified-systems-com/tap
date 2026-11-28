"""TAP's settings with the upgrade probe installed at the variant ``TAP_UPGRADE_PROBE`` names."""

import os

from tap.settings import *  # noqa: F403
from tap.settings import INSTALLED_APPS
from tap_boot.tests.upgrade_probe import ENV, VARIANTS

VARIANT = os.environ.get(ENV, "")
if VARIANT not in VARIANTS:
    raise RuntimeError(f"{ENV} must be one of {VARIANTS}, got {VARIANT!r}")

INSTALLED_APPS = [*INSTALLED_APPS, "tap_boot.tests.upgrade_probe.apps.UpgradeProbeConfig"]
MIGRATION_MODULES = {"tap_upgrade_probe": f"tap_boot.tests.upgrade_probe.migrations_{VARIANT}"}
