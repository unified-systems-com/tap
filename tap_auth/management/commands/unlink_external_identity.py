"""`manage.py unlink_external_identity` — remove an upstream identity's link (owner ruling Q181c).

    manage.py unlink_external_identity --provider <id> --subject <value> --as <admin username> --reason "<why>"

The mirror of ``link_external_identity``: the same ``--provider`` (an ``auth.idp_jwt`` issuer or a ``saml``
provider), ``auth.manage_users`` required of ``--as``, and an audit record. The next call or sign-in with
that subject is refused, and every session of its TAP user ends on its next request, whichever way it
signed in (the user's session auth salt is rotated, req-tap-auth-saml-session-4).
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Remove an upstream identity's link to a TAP user and end that user's sessions. Audited."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--provider", required=True, help="An auth.idp_jwt issuer id or a saml provider id.")
        parser.add_argument("--subject", required=True, help="The linked subject value, exactly.")
        parser.add_argument("--as", required=True, dest="as_user", metavar="USERNAME", help="The acting administrator.")
        parser.add_argument("--reason", required=True, help="Why; written to the audit record.")

    def handle(self, *args: Any, **options: Any) -> None:
        from tap_auth.errors import AuthzError
        from tap_auth.identity_links import LinkError, unlink_identity
        from tap_auth.management.commands.link_external_identity import resolve_admin

        admin = resolve_admin(options["as_user"])
        try:
            unlink_identity(
                admin, provider_id=options["provider"], subject=options["subject"], reason=options["reason"]
            )
        except AuthzError as exc:
            raise CommandError(f"Denied ({exc.reason}): {options['as_user']} lacks auth.manage_users.") from exc
        except LinkError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            f"unlinked a subject under {options['provider']}; every session of its TAP user ends on its next request"
        )
