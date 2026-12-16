"""`manage.py link_external_identity` — link an upstream identity to a TAP user, or remove the link.

How an operator states which upstream subject is which TAP user (spec-tap-auth-agent-oauth-v0,
req-tap-auth-idp-jwt-4; owner ruling Q166b). A link always wins over the issuer's optional verified-email
match (req-tap-auth-idp-jwt-9), and unlinking a subject stops it even when its token carries a matching
email. Nothing is created automatically.

    manage.py link_external_identity --issuer <auth.idp_jwt id> --subject <user claim value> --user <username>
    manage.py link_external_identity --issuer <id> --subject <value> --unlink

- ``--issuer`` must be an issuer the boot record's ``auth.idp_jwt`` declares.
- ``--user`` names an existing, active TAP user by username; the command never creates one.
- A subject already linked to another user is refused; unlink it first. Relinking to the same user is a no-op.
- ``--unlink`` deactivates the link, so the next call with that subject is refused (``unknown_principal``).

Output never prints the subject in full.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError


def _redact(subject: str) -> str:
    return subject[:2] + "…" if len(subject) > 2 else "…"


class Command(BaseCommand):
    help = "Link an upstream identity (an auth.idp_jwt issuer's subject) to an existing TAP user, or unlink it."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--issuer", required=True, help="The id of an auth.idp_jwt issuer in the boot record.")
        parser.add_argument("--subject", required=True, help="The value of the issuer's user claim for this person.")
        target = parser.add_mutually_exclusive_group(required=True)
        target.add_argument("--user", help="The username of the existing, active TAP user this subject is.")
        target.add_argument("--unlink", action="store_true", help="Deactivate this subject's link.")

    def handle(self, *args: Any, **options: Any) -> None:
        from django.contrib.auth import get_user_model
        from django.db import transaction

        from tap_auth.idp_jwt import PROVIDER_TYPE, issuers, link_provider_id
        from tap_auth.models import ExternalIdentity, ExternalIdentityStatus

        issuer_id: str = options["issuer"]
        subject: str = options["subject"]
        if not subject.strip() or subject != subject.strip():
            raise CommandError("--subject must be the claim value exactly, with no surrounding spaces")
        issuer = next((entry for entry in issuers() if entry.id == issuer_id), None)
        if issuer is None:
            raise CommandError(f"{issuer_id!r} is not an issuer this install's boot record declares in auth.idp_jwt")
        # Links live under the id AND the issuer URL, so re-pointing an id at another issuer never carries
        # the old issuer's links over (tap_auth.idp_jwt.link_provider_id).
        provider_id = link_provider_id(issuer)
        shown = f"{issuer_id}:{_redact(subject)}"

        with transaction.atomic():
            link = (
                ExternalIdentity.objects.select_for_update()
                .filter(provider_id=provider_id, subject=subject)
                .select_related("user")
                .first()
            )
            # Before any write: a row of another provider type is never this command's to change.
            if link is not None and link.provider_type != PROVIDER_TYPE:
                raise CommandError(f"{shown} belongs to a {link.provider_type!r} provider, not an idp_jwt issuer")
            if options["unlink"]:
                if link is None or link.status != ExternalIdentityStatus.ACTIVE:
                    raise CommandError(f"{shown} is not linked")
                link.status = ExternalIdentityStatus.DEACTIVATED
                link.save(update_fields=["status", "last_seen"])
                self.stdout.write(f"unlinked {shown} from {link.user.get_username()}")
                return

            user = get_user_model().objects.filter(username=options["user"]).first()
            if user is None or not user.is_active:
                raise CommandError(f"no active TAP user named {options['user']!r}; this command never creates one")
            if link is not None and link.user_id != user.pk and link.status == ExternalIdentityStatus.ACTIVE:
                raise CommandError(f"{shown} is linked to another user; unlink it first")
            if link is None:
                ExternalIdentity.objects.create(
                    provider_id=provider_id, provider_type=PROVIDER_TYPE, subject=subject, user=user
                )
            else:
                link.user = user
                link.status = ExternalIdentityStatus.ACTIVE
                link.save(update_fields=["user", "status", "last_seen"])
        self.stdout.write(f"linked {shown} to {user.get_username()}")
