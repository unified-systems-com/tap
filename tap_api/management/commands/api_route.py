"""Switch one app's API mount on or off: the operator's route switch (req-tap-api-route-switch).

    manage.py api_route on <app_label> --as <username>
    manage.py api_route off <app_label> --as <username>
    manage.py api_route status

Copied from ``activate_receiver``: the shell is a trusted surface, ``--as`` is a claim, the capability
check is real, and the row's history records the named operator. ``on`` runs the app's
``api_route_preflight()`` and refuses, naming each problem, while any remains. ``off`` never runs it.
"""

from __future__ import annotations

from typing import Any

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError, CommandParser

from tap_auth.actors import acting_as
from tap_auth.errors import AuthzError


class Command(BaseCommand):
    help = "Switch an /api/<app_label>/ mount's non-session access on or off, or list every switch."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("action", choices=["on", "off", "status"])
        parser.add_argument("app_label", nargs="?", help="The app whose mount to switch (on/off).")
        parser.add_argument(
            "--as", dest="operator", help="Username of the operator (on/off; must hold the capability)."
        )

    def handle(self, *args: Any, **options: Any) -> None:
        from tap_api.mounts import installed_mounts
        from tap_api.switch import SwitchRefused, is_serving, set_serving

        action = options["action"]
        if action == "status":
            for mount in installed_mounts():
                if mount.switched:
                    state = "on" if is_serving(mount.label) else "off"
                    self.stdout.write(f"{mount.prefix}\t{state}\t{','.join(sorted(mount.kinds))}")
            return
        label, operator_name = options["app_label"], options["operator"]
        if not label or not operator_name:
            raise CommandError(f"api_route {action} needs <app_label> and --as <username>")
        user_model = get_user_model()
        try:
            operator = user_model.objects.get(username=operator_name)
        except user_model.DoesNotExist as exc:
            raise CommandError(f"no user {operator_name!r}") from exc
        try:
            with acting_as(operator):
                result = set_serving(label, action == "on", user=operator)
        except AuthzError as exc:
            raise CommandError(f"refused: {exc}") from exc
        except SwitchRefused as exc:
            detail = "".join(f"\n  - {p}" for p in exc.problems)
            raise CommandError(f"{exc}{detail}") from exc
        note = "" if result.changed else " (already)"
        self.stdout.write(self.style.SUCCESS(f"/api/{label}/: {action}{note}, by {operator.get_username()}"))
