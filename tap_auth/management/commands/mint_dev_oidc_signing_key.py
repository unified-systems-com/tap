"""`manage.py mint_dev_oidc_signing_key` — print a fresh dev signing-key envelope for the agent authorization server.

Dev-only (owner ruling 2026-12-06, Q11a): it refuses unless this install's boot profile is a ``dev_local``
profile. A deployment's signing key is provisioned like any other install secret (``provision-secrets``),
never minted by TAP.

It prints the ``*.secret.json`` envelope on stdout and writes nothing itself, because the secrets
directory is read-only inside the stack. Install it on the host into the shared dev secrets root, once,
through a private temporary file so a failed run never truncates a working key and the key is never
readable by other local users:

    (umask 077 && tmp=$(mktemp) && trap 'rm -f "$tmp"' EXIT && \
     scripts/dc exec -T web uv run --no-sync python manage.py mint_dev_oidc_signing_key \
         --key agent-oauth-dev > "$tmp" && \
     [ ! -e ~/tap-secrets/auth/agent-oauth-dev.secret.json ] && \
     mv "$tmp" ~/tap-secrets/auth/agent-oauth-dev.secret.json)

It exits non-zero unless the key was installed, and never replaces an existing one: rotating the key is a
deliberate removal first.

The key is RSA 3072: above the 2048-bit floor TAP enforces, at NIST's 128-bit security strength.
"""

from __future__ import annotations

import json
import os
from typing import Any, Final

from django.core.management.base import BaseCommand, CommandError

#: RSA modulus for a minted dev key (NIST SP 800-57: 3072 bits gives 128-bit security strength).
DEV_KEY_BITS: Final = 3072


class Command(BaseCommand):
    help = "Print a fresh dev signing-key envelope (kind oidc_signing_key) for the agent authorization server."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument(
            "--key", required=True, help="The secret key, as named by auth.agent_oauth.signing_key_secret."
        )

    def handle(self, *args: Any, **options: Any) -> None:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa

        from tap_auth.passkey.dev_record import resolve_profile_kind

        profile = os.environ.get("TAP_BOOT_PROFILE", "")
        if resolve_profile_kind() != "dev_local":
            raise CommandError(
                f"boot profile {profile!r} is not a dev_local profile; a deployment's signing key is provisioned, "
                "not minted (provision-secrets)"
            )
        key = str(options["key"])
        private_key = rsa.generate_private_key(public_exponent=65537, key_size=DEV_KEY_BITS)
        pem = private_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ).decode()
        envelope = {
            "scope": "auth",
            "key": key,
            "kind": "oidc_signing_key",
            "description": f"Dev-only RSA {DEV_KEY_BITS} signing key for the agent authorization server, minted by "
            "manage.py mint_dev_oidc_signing_key. Never commit it; never use it outside dev.",
            "data": {"private_key_pem": pem},
        }
        self.stdout.write(json.dumps(envelope, indent=2))
