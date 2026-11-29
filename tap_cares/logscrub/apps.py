"""The app listed last in INSTALLED_APPS, so its ready() runs after every other app's.

A library that attaches its own log handler when imported (lark, pyasn1) is often imported by
another app's ready(), after tap_cares' own. Here, at the end of Django's setup, every live handler
without the scrubbing formatter gets one around its own and is named in the boot log
(req-tap-cares-secrets-masker-7, owner ruling 2026-11-28 cares-config Q17a). A handler attached
after setup is named by the tap_cares.W002 system check.
"""

import logging

from django.apps import AppConfig

logger = logging.getLogger(__name__)


class LogScrubConfig(AppConfig):
    name = "tap_cares.logscrub"
    label = "tap_cares_logscrub"
    verbose_name = "TAP log scrub (last app)"

    def ready(self) -> None:
        from tap.secret_masker import scrub_live_handlers

        for handler in scrub_live_handlers():
            logger.info("[b5d3] log handler %s now writes through the scrubbing formatter", handler)
