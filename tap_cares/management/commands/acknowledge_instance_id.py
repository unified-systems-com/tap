"""`manage.py acknowledge_instance_id`: accept a vendor install's new id under an existing instance name.

Owner ruling ID6 (a): a vendor install-id change under one ``instance_name`` is always refused
(``instance_id_mismatch``), within a configuration and across configurations. When the change is legitimate,
a reinstall that keeps the name, an operator holding ``cares.configure`` acknowledges the new id:

    manage.py acknowledge_instance_id <secret_kind> <instance_name> --id <new id> --as <username> --reason "<why>"

Runs of the instance then compare against the acknowledged id, and against nothing recorded before it.
Every argument is required. The write is a labelled grid batch under the operator, and the
``instance_id_acknowledgement`` node's history keeps each acknowledgement (req-tap-cares-secrets-instance-8).
"""

from __future__ import annotations

from typing import Any

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError, CommandParser

from tap_auth.actors import acting_as


class Command(BaseCommand):
    help = "Acknowledge a vendor install's new id under an existing instance name (owner ruling ID6)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("secret_kind", help="The envelope's secret kind, e.g. tenable_io.")
        parser.add_argument("instance_name", help="The envelope's instance_name, as written.")
        parser.add_argument("--id", dest="vendor_id", required=True, help="The new id the vendor reports.")
        parser.add_argument(
            "--as", dest="operator", required=True, help="Username of the operator (must hold cares.configure, grid.read and grid.write)."
        )
        parser.add_argument("--reason", required=True, help="Why the id changed, e.g. 'reinstalled 2026-12-07'.")

    def handle(self, *args: Any, **options: Any) -> None:
        from tap_auth.errors import AuthzError
        from tap_cares.services.instance_identity import AcknowledgementRefused, acknowledge_instance_id

        try:
            operator = get_user_model().objects.get(username=options["operator"])
        except get_user_model().DoesNotExist as exc:
            raise CommandError(f"no user {options['operator']!r}") from exc
        try:
            with acting_as(operator):
                node = acknowledge_instance_id(
                    secret_kind=options["secret_kind"],
                    instance_name=options["instance_name"],
                    vendor_id=options["vendor_id"],
                    reason=options["reason"],
                )
        except (AuthzError, AcknowledgementRefused) as exc:
            raise CommandError(f"refused: {exc}") from exc
        self.stdout.write(
            f"acknowledged id {node.acknowledged_id!r} for {node.secret_kind} instance {node.instance_name!r} "
            f"({node.entity_id})"
        )
