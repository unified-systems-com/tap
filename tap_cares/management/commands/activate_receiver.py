"""Activate, deactivate or reload one receiver's run configuration: the operator's switch.

req-tap-cares-receiver-activation. Calls the one sanctioned writer,
``tap_cares.services.reception``, as the named operator (``--as``), who must hold
``cares.activate_receivers``. Copied from ``arm_emitter``: the shell is a trusted surface, ``--as`` is
a claim, the capability check is real, and the audit batch records both that name and the OS user.

    manage.py activate_receiver <run configuration entity id> --on --as <username>
    manage.py activate_receiver <run configuration entity id> --off --as <username>
    manage.py activate_receiver <run configuration entity id> --reload --as <username>
"""

from __future__ import annotations

from typing import Any

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError, CommandParser

from tap_auth.actors import acting_as
from tap_auth.errors import AuthzError
from tap_cares.services import activate_receiver, deactivate_receiver, reload_receiver
from tap_cares.services.reception import ActivationRefused


class Command(BaseCommand):
    help = "Activate (--on), deactivate (--off) or reload (--reload) one receiver run configuration, as the named operator."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("run_configuration", help="The RunConfiguration's entity id.")
        switch = parser.add_mutually_exclusive_group(required=True)
        switch.add_argument("--on", action="store_true", help="Active: bind the present and open the receiver.")
        switch.add_argument("--off", action="store_true", help="Inactive: the receiver's path is unmounted.")
        switch.add_argument(
            "--reload", action="store_true", help="Re-check and move an active receiver's whole binding in one write."
        )
        parser.add_argument(
            "--as",
            dest="operator",
            required=True,
            help="Username of the operator (must hold cares.activate_receivers).",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        user_model = get_user_model()
        try:
            operator = user_model.objects.get(username=options["operator"])
        except user_model.DoesNotExist as exc:
            raise CommandError(f"no user {options['operator']!r}") from exc
        verb = activate_receiver if options["on"] else (reload_receiver if options["reload"] else deactivate_receiver)
        try:
            with acting_as(operator):
                record = verb(options["run_configuration"])
        except AuthzError as exc:
            raise CommandError(f"refused: {exc}") from exc
        except (ActivationRefused, ValueError) as exc:
            raise CommandError(str(exc)) from exc
        after = record["after"]
        self.stdout.write(
            self.style.SUCCESS(
                f"{record['receiver']} / {record['run_configuration_id']}: {after['desired_state'].upper()} "
                f"(version {after['activated_receiver_version']}, source {str(after['activated_source_hash'])[:12]}, "
                f"revision {after['activated_version']}); audit batch {record['batch']} by {record['operator']}"
            )
        )
