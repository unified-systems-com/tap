"""Arm or disarm a collector's reconcile authority — the operator's switch (Issue# 655 - tap).

``Collector`` is INTERNAL_ONLY, so the switch is not reachable through the public verbs; this
command calls the one sanctioned path, ``tap_cares.services.arm_reconcile``, as the named
operator (``--as``), who must hold ``cares.arm_reconcile``. The shell is a trusted surface —
whoever can run ``manage.py`` on the box already holds the database — so ``--as`` is a claim,
not an authentication: the capability check is real (an account without it is refused), the
attribution is what the shell operator said, and the audit batch records BOTH that name and
the OS user the shell ran as (``shell_user``). An authenticated surface (the Administrivia
control) is the plugin follow-up. Off stays the default.

This is the collector's switch, one of two: a run retires only when it and the run configuration's
``reconcile_authority`` are both on, and the budget is the configuration's ``reconcile_budget``
(``req-tap-cares-runconfig-reconcile``). The command takes no budget.

    manage.py arm_reconcile <collector_registry> --on --as <username>
    manage.py arm_reconcile <collector_registry> --off --as <username>
"""

from __future__ import annotations

from typing import Any

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError, CommandParser

from tap_auth.actors import acting_as
from tap_auth.errors import AuthzError
from tap_cares.exceptions import CollectorNotFoundError
from tap_cares.services import arm_reconcile
from tap_grid.reconcile import ReconcileError


class Command(BaseCommand):
    help = (
        "Arm (--on) or disarm (--off) a collector's reconcile switch, as the named operator. A run retires only "
        "when this switch and its run configuration's reconcile_authority are both on; the budget is the "
        "configuration's reconcile_budget."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("collector_registry", help="The Collector node's scope:key (collector_registry).")
        switch = parser.add_mutually_exclusive_group(required=True)
        switch.add_argument(
            "--on",
            action="store_true",
            help="Switch on: a run of this collector may retire, where its configuration's switch is on too.",
        )
        switch.add_argument(
            "--off",
            action="store_true",
            help="Switch off (the default): no run of this collector retires anything, whatever its configuration says.",
        )
        parser.add_argument(
            "--as", dest="operator", required=True, help="Username of the operator (must hold cares.arm_reconcile)."
        )

    def handle(self, *args: Any, **options: Any) -> None:
        user_model = get_user_model()
        try:
            operator = user_model.objects.get(username=options["operator"])
        except user_model.DoesNotExist as exc:
            raise CommandError(f"no user {options['operator']!r}") from exc
        try:
            with acting_as(operator):
                record = arm_reconcile(options["collector_registry"], authority=bool(options["on"]))
        except AuthzError as exc:
            raise CommandError(f"refused: {exc}") from exc
        except (CollectorNotFoundError, ReconcileError) as exc:
            raise CommandError(str(exc)) from exc
        after = record["after"]
        self.stdout.write(
            self.style.SUCCESS(
                f"{record['collector']}: reconcile authority {'ON' if after['authority'] else 'OFF'}, "
                f"was {record['before']['authority']}; audit batch {record['batch']} by {record['operator']}"
            )
        )
