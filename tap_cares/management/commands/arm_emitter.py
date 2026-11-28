"""Arm or disarm one run configuration of an emitter: the operator's approval to send.

req-tap-cares-runconfig-emitter-arming, req-tap-cares-v0-emitter-12. Calls the one sanctioned
writer, ``tap_cares.services.arm_emitter``, as the named operator (``--as``), who must hold
``cares.arm_emitters``. As with ``arm_reconcile``, the shell is a trusted surface: ``--as`` is a
claim, the capability check is real, and the audit batch records both that name and the OS user.

    manage.py arm_emitter <run configuration entity id> --on --as <username>
    manage.py arm_emitter <run configuration entity id> --off --as <username>
"""

from __future__ import annotations

from typing import Any

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError, CommandParser

from tap_auth.actors import acting_as
from tap_auth.errors import AuthzError
from tap_cares.services import arm_emitter
from tap_cares.services.emission import ArmingRefused


class Command(BaseCommand):
    help = "Arm (--on) or disarm (--off) one emitter run configuration, as the named operator."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("run_configuration", help="The RunConfiguration's entity id.")
        switch = parser.add_mutually_exclusive_group(required=True)
        switch.add_argument("--on", action="store_true", help="Armed: runs of this configuration may send.")
        switch.add_argument("--off", action="store_true", help="Disarmed: every run is a dry run.")
        parser.add_argument(
            "--as", dest="operator", required=True, help="Username of the operator (must hold cares.arm_emitters)."
        )

    def handle(self, *args: Any, **options: Any) -> None:
        user_model = get_user_model()
        try:
            operator = user_model.objects.get(username=options["operator"])
        except user_model.DoesNotExist as exc:
            raise CommandError(f"no user {options['operator']!r}") from exc
        try:
            with acting_as(operator):
                record = arm_emitter(options["run_configuration"], on=bool(options["on"]))
        except AuthzError as exc:
            raise CommandError(f"refused: {exc}") from exc
        except (ArmingRefused, ValueError) as exc:
            raise CommandError(str(exc)) from exc
        after = record["after"]
        self.stdout.write(
            self.style.SUCCESS(
                f"{record['emitter']} / {record['run_configuration_id']}: "
                f"{'ARMED' if after['send_authority'] else 'DISARMED'} (version {after['armed_emitter_version']}, "
                f"source {after['armed_source_hash'][:12]}, revision {after['armed_version']}); "
                f"audit batch {record['batch']} by {record['operator']}"
            )
        )
