"""TAP's adapter for allauth's OAuth / OpenID Connect authorization server (spec-tap-auth-agent-oauth-v0).

Installed only when the boot profile's ``auth.agent_oauth`` enables the server (``tap/settings.py``,
``IDP_OIDC_ADAPTER``). It supplies what allauth leaves to the deployer, as the 65.23 inventory in the
spec's Prior Art lists:

- **The issuer** is the instance's one canonical public origin, the passkey origin, never the request's
  host (req-tap-auth-oauth-server-2). allauth's default derives it from the request.
- **The signing key** comes from the install secret the profile names (kind ``oidc_signing_key``),
  through the same runtime-secrets reader the login providers use. It is held in memory and never put
  in settings. An RSA key below 2048 bits is refused, because allauth does not check key size.
- **The scopes** are capability names (req-tap-auth-oauth-scopes): the capabilities that the
  registered ``tap_ai`` tools declare, read and write, derived from the registry and never hand-listed.
- **Resources** (RFC 8707; contract #2 AUD1-AUD6): a client may name any bearer mount serving right now
  in :mod:`tap_auth.bearer_routes`; :mod:`tap_auth.idp_views` replaces it with the one instance audience
  ``<canonical origin>/api/`` before allauth reads it, and this adapter accepts nothing else.
- **Discovery** advertises only the authorization code with S256 PKCE and refresh.
"""

from __future__ import annotations

import functools
from pathlib import Path
from typing import Any, Literal

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, ValidationError
from jsonschema import Draft202012Validator

from tap.jsonfiles import JsonFileError, load_json_file, load_schema
from tap.runtime_secrets import RuntimeSecretError, apply_source, find_secret_file, load_secret_envelope
from tap.secret_naming import SECRET_SUFFIX
from tap_auth.origin import canonical_origin

#: RSA modulus floor for the ID-token signing key (req-tap-auth-oauth-server).
MIN_RSA_BITS = 2048

_SCHEMA_PATH = Path(__file__).resolve().parent / "schemas" / "oidc_signing_key.schema.json"


class SigningKeyError(ImproperlyConfigured):
    """The signing-key secret is missing, malformed, not RSA, or too small. The message names no key material."""


@functools.lru_cache(maxsize=1)
def _validator() -> Draft202012Validator:
    return Draft202012Validator(load_schema(_SCHEMA_PATH))


def _secrets_roots() -> list[Path]:
    """Where the signing key may live: the configured secrets root, then what this installation minted."""
    from tap import secrets_root

    roots = []
    configured = getattr(settings, "TAP_SECRETS_ROOT", "")
    if configured and Path(configured).is_dir():
        roots.append(Path(configured))
    minted = secrets_root.minted()
    if minted is not None and minted.is_dir():
        roots.append(minted)
    if not roots:
        raise SigningKeyError(
            "neither TAP_SECRETS_ROOT nor this installation's minted secrets hold anything; "
            "cannot resolve the OIDC signing key"
        )
    return roots


def _find_signing_key_file(scope: str, key: str) -> Path:
    """The one envelope for ``scope:key`` across the roots; two is refused, never chosen between."""
    found: list[Path] = []
    last: RuntimeSecretError | None = None
    for root in _secrets_roots():
        try:
            found.append(find_secret_file(root, scope, key))
        except RuntimeSecretError as exc:
            # Only "this root holds no such file" moves on to the next root. A file of that name that
            # is present but unreadable, oversized or misdeclared is a refusal, never a reason to sign
            # with a key from the other place.
            if any(root.rglob(f"{key}{SECRET_SUFFIX}")):
                raise
            last = exc
    if len(found) > 1:
        raise RuntimeSecretError(
            f"secret {scope}:{key} exists both as a provisioned secret and as one this installation minted; "
            "remove one"
        )
    if not found:
        raise last or RuntimeSecretError(f"no secret file found for {scope}:{key}")
    return found[0]


def load_signing_key_pem(key: str, *, scope: str = "auth") -> str:
    """Read, validate and size-check the signing-key secret ``scope:key``; return its PEM.

    Every failure raises :class:`SigningKeyError` naming the secret and what is wrong, never the material.
    """
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.serialization import load_pem_private_key

    from tap import secrets_root
    from tap.secret_masker import safe_exception_text

    try:
        path = _find_signing_key_file(scope, key)
        doc: dict[str, Any] = load_json_file(path)
        sourced = isinstance(doc.get("metadata"), dict) and bool(doc["metadata"].get("source"))
        minted = secrets_root.minted()
        if sourced and minted is not None and path.is_relative_to(minted):
            # A minted secret holds its value inline (req-tap-bake-minted-secrets); one that routes to a
            # source was not written by the initializer and is never resolved through that source.
            raise RuntimeSecretError(
                f"secret {scope}:{key} in this installation's minted secrets routes its value to a secret "
                "source; a minted secret holds its value inline"
            )
        if sourced:
            doc = {**doc, "data": dict(apply_source(load_secret_envelope(path)).data)}
    except (RuntimeSecretError, JsonFileError) as exc:
        raise SigningKeyError(f"signing key secret {scope}:{key}: {safe_exception_text(exc)}") from None
    errors = sorted(_validator().iter_errors(doc), key=lambda e: list(e.path))
    if errors:
        detail = "; ".join(f"{list(e.path) or '<root>'}: failed '{e.validator}'" for e in errors)
        raise SigningKeyError(f"signing key secret {scope}:{key} failed its schema: {detail}")
    pem = str(doc["data"]["private_key_pem"])
    try:
        private_key = load_pem_private_key(pem.encode("utf-8"), password=None)
    except ValueError, TypeError:
        raise SigningKeyError(
            f"signing key secret {scope}:{key} is not a readable unencrypted PEM private key"
        ) from None
    if not isinstance(private_key, rsa.RSAPrivateKey):
        raise SigningKeyError(f"signing key secret {scope}:{key} is not an RSA key; allauth signs RS256 only")
    if private_key.key_size < MIN_RSA_BITS:
        raise SigningKeyError(
            f"signing key secret {scope}:{key} is {private_key.key_size} bits; at least {MIN_RSA_BITS} are required"
        )
    return pem


@functools.lru_cache(maxsize=1)
def _configured_private_keys() -> tuple[Any, ...]:
    from allauth.idp.oidc.models import PrivateKey

    block = getattr(settings, "TAP_AGENT_OAUTH", {}) or {}
    key = block.get("signing_key_ref")
    if not key:
        raise SigningKeyError("auth.agent_oauth.signing_key_ref is not stated")
    return (PrivateKey(pem=load_signing_key_pem(str(key))),)


def tool_scopes() -> list[str]:
    """The scope vocabulary: every capability in any registered ``tap_ai`` tool's declared set, sorted.

    The union of the whole declared sets, read and write tools alike (req-tap-auth-oauth-scopes-11): the
    admitting capability, ``also_requires`` and ``may_require``. So a tool's secondary capability (``grid.read``
    for ``grid.history.timeline``) and a capability only some inputs need (``grid.delete`` for
    ``grid.grift.submit``) can each be granted as a scope. A capability no registered tool declares is in no
    vocabulary, so it is refused at authorization, at client registration and in an ``auth.idp_jwt`` issuer.

    This is the one place the vocabulary is derived: allauth's scope choices, ``scopes_supported`` in both
    metadata documents, ``register_oauth_client`` and the ``auth.idp_jwt`` boot check all read it.
    """
    from tap_ai import registry

    return sorted({capability for tool in registry.all_tools() for capability in tool.capabilities})


try:  # allauth.idp.oidc is importable whether or not it is installed; the adapter is only used when it is.
    from allauth.idp.oidc.adapter import DefaultOIDCAdapter
    from allauth.idp.oidc.internal.private_keys import filter_keys
except ImportError:  # pragma: no cover - allauth is a core dependency
    DefaultOIDCAdapter = object


class TapOIDCAdapter(DefaultOIDCAdapter):
    """TAP's issuer, signing key, scope vocabulary and resource check (module docstring)."""

    def get_issuer(self) -> str:
        return canonical_origin()

    def list_private_keys(
        self,
        *,
        did_activate: Literal[True] | None = None,
        is_active: Literal[True] | None = None,
    ) -> list[Any]:
        keys: list[Any] = filter_keys(list(_configured_private_keys()), did_activate=did_activate, is_active=is_active)
        return keys

    def get_scope_choices(self) -> list[tuple[str, Any]]:
        return [(scope, scope) for scope in tool_scopes()]

    def get_default_scopes(self, *, client: Any, **kwargs: Any) -> list[str]:
        # Explicit: a client gets only the scopes registered on it; never "every supported scope"
        # (allauth 65.23's default for CIMD and dynamically registered clients).
        return list(client.get_default_scopes() or client.get_scopes())

    def validate_resource_uris(self, *, uris: list[str], **kwargs: Any) -> None:
        # By the time allauth asks, tap_auth.idp_views has replaced every serving mount with the one
        # instance audience (AUD6). Anything still here was not a serving mount: refused.
        from tap_auth.agent_tokens import instance_audience

        audience = instance_audience()
        for uri in uris:
            if uri != audience:
                raise ValidationError("unknown resource")

    def populate_server_metadata(self, data: dict[str, Any]) -> None:
        """Advertise only what TAP serves: the authorization code with S256 PKCE, and refresh (gap c).

        allauth's document names every grant and endpoint it ships; the ones IDP_SURFACE closes are
        removed so a client never discovers a route that answers 404.
        """
        for key in (
            "device_authorization_endpoint",
            "end_session_endpoint",
            "userinfo_endpoint",
            "introspection_endpoint",
            "introspection_endpoint_auth_methods_supported",
            "registration_endpoint",
            "client_id_metadata_document_supported",
        ):
            data.pop(key, None)
        data["grant_types_supported"] = ["authorization_code", "refresh_token"]
        data["response_types_supported"] = ["code"]
        data["code_challenge_methods_supported"] = ["S256"]
