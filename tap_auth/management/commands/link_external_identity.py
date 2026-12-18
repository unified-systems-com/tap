"""`manage.py link_external_identity` — link an upstream identity to a TAP user (owner ruling Q181c).

One command for both kinds that sign people in only through an explicit link: an ``auth.idp_jwt`` issuer
(``req-tap-auth-idp-jwt-4``) and a ``saml`` provider (``req-tap-auth-saml-identity-3``).

    manage.py link_external_identity --provider <id> --subject <value> --user-id <TAP user id> \
        --as <admin username> --reason "<why>"

- ``--provider`` names either an ``auth.idp_jwt`` issuer or a ``saml`` provider; an id that is both or
  neither is refused.
- ``--as`` is the administrator acting; they must hold ``auth.manage_users``. Every link writes an audit
  record naming them and the reason.
- ``--user-id`` names an existing, active TAP user; the command never creates one.
- A subject already linked to another user is refused; unlink it first (``unlink_external_identity``).

v0.8.0's ``--issuer``, ``--user`` and ``--unlink`` were removed in v0.8.1 (docs/UPGRADING.md). Output
never prints the subject.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError

#: v0.8.0's flags, removed (Q181c): each names its replacement in the error.
_REMOVED: dict[str, str] = {
    "--issuer": "--provider",
    "--user": "--user-id",
    "--unlink": "manage.py unlink_external_identity",
}


def resolve_admin(username: str) -> Any:
    """The active administrator acting, by username."""
    from django.contrib.auth import get_user_model

    admin = get_user_model().objects.filter(username=username, is_active=True).first()
    if admin is None:
        raise CommandError(f"--as {username!r} is not an active TAP user")
    return admin


class Command(BaseCommand):
    help = "Link an upstream identity (an auth.idp_jwt issuer's or a saml provider's subject) to a TAP user. Audited."

    def run_from_argv(self, argv: list[str]) -> None:
        for arg in argv[2:]:
            flag = arg.split("=", 1)[0]
            if flag in _REMOVED:
                raise SystemExit(f"{flag} was removed in v0.8.1; use {_REMOVED[flag]} (see docs/UPGRADING.md)")
        super().run_from_argv(argv)

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--provider", required=True, help="An auth.idp_jwt issuer id or a saml provider id.")
        parser.add_argument("--subject", required=True, help="The user claim's or subject attribute's value, exactly.")
        parser.add_argument("--user-id", required=True, type=int, dest="user_id", help="The existing TAP user's id.")
        parser.add_argument("--as", required=True, dest="as_user", metavar="USERNAME", help="The acting administrator.")
        parser.add_argument("--reason", required=True, help="Why; written to the audit record.")

    def handle(self, *args: Any, **options: Any) -> None:
        from tap_auth.errors import AuthzError
        from tap_auth.identity_links import LinkError, link_identity

        admin = resolve_admin(options["as_user"])
        try:
            link = link_identity(
                admin,
                provider_id=options["provider"],
                subject=options["subject"],
                user_id=options["user_id"],
                reason=options["reason"],
            )
        except AuthzError as exc:
            raise CommandError(f"Denied ({exc.reason}): {options['as_user']} lacks auth.manage_users.") from exc
        except LinkError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(f"linked a {link.provider_type} subject under {options['provider']} to user {link.user_id}")
