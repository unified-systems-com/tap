"""Enable a schedule, as the named operator (req-tap-cares-scheduler-command).

    manage.py enable_schedule <schedule entity id> --as <username>

Calls ``tap_cares.services.set_schedule_enabled``; see ``_schedule_toggle``.
"""

from __future__ import annotations

from typing import ClassVar

from tap_cares.management.commands._schedule_toggle import ScheduleToggleCommand


class Command(ScheduleToggleCommand):
    help = "Enable a schedule, as the named operator."
    ENABLED: ClassVar[bool] = True
