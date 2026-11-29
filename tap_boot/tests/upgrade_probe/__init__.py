"""A synthetic later migration for the upgrade harness's pre-R mode (req-boot-upgrade-parity-6).

Until the reset release exists there is no older release to upgrade from, so the harness's own
test builds the SOURCE from the current models with this app at its ``source`` variant (one
migration), and upgrades it to the ``head`` variant: a ``0002`` that adds a column to the probe's
table and rewrites a populated fixture column it declares (``tap_transforms``). The ``corrupt``
variant's ``0002`` is the same migration with one undeclared write more, which the meaning check
must fail on. Installed only through ``tap_boot.tests.upgrade_probe.settings``, never in a real
instance; the variant is the ``TAP_UPGRADE_PROBE`` environment variable.
"""

ENV = "TAP_UPGRADE_PROBE"
SOURCE = "source"
HEAD = "head"
CORRUPT = "corrupt"
VARIANTS = (SOURCE, HEAD, CORRUPT)
SETTINGS = "tap_boot.tests.upgrade_probe.settings"
