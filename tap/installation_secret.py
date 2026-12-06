"""Resolve a boot record's ``secret_key`` pointer into memory (req-tap-bake-identity-declared, tap#1731).

Kept apart from ``tap/installation_identity.py``, which must stay stdlib-only (the entrypoint runs it
with the image's interpreter before any venv). This half needs the secret resolver
(``tap.runtime_secrets``, source-aware: ``aws_secrets_manager`` through the secret-source seam) and
is import-safe at settings time. The value is returned in memory only: never written, never logged.
"""

from __future__ import annotations

from tap import secrets_root
from tap.installation_identity import SECRET_KEY_FIELD, SECRET_KEY_KIND, IdentityDeclaration, IdentityError
from tap.runtime_secrets import RuntimeSecretError, resolve_secret_envelope
from tap.secret_masker import safe_exception_text


def resolve_secret_key(declaration: IdentityDeclaration) -> str:
    """Resolve a ``secret_key`` pointer into memory. Never written anywhere, never logged."""
    root = secrets_root.resolve()
    if root is None:
        raise IdentityError(
            f"identity.secret_key points at secret {declaration.secret_ref!r}, but TAP_SECRETS_ROOT is not set"
        )
    scope, key = declaration.secret_ref.split(":", 1)
    try:
        envelope = resolve_secret_envelope(root, scope, key)
    except RuntimeSecretError as exc:
        raise IdentityError(
            f"identity.secret_key: secret {declaration.secret_ref!r} could not be resolved: {safe_exception_text(exc)}"
        ) from None
    if envelope.kind != SECRET_KEY_KIND:
        raise IdentityError(
            f"identity.secret_key: secret {declaration.secret_ref!r} has kind {envelope.kind!r}, "
            f"expected {SECRET_KEY_KIND!r}"
        )
    value = envelope.data.get(SECRET_KEY_FIELD)
    if not isinstance(value, str) or not value.strip():
        raise IdentityError(
            f"identity.secret_key: secret {declaration.secret_ref!r} holds no non-empty {SECRET_KEY_FIELD!r} "
            "string in its data"
        )
    return value.strip()
