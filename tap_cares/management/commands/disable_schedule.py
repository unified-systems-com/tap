"""Disable a schedule, as the named operator (req-tap-cares-scheduler-command).

    manage.py disable_schedule <schedule entity id> --as <username>

Calls ``tap_cares.services.set_schedule_enabled``; see ``_schedule_toggle``. A disabled schedule
fires nothing; a run already started is not stopped.
"""

from __future__ import annotations

from typing import ClassVar

from tap_cares.management.commands._schedule_toggle import ScheduleToggleCommand


class Command(ScheduleToggleCommand):
    help = "Disable a schedule, as the named operator."
    ENABLED: ClassVar[bool] = False
