"""tap_auth-owned declaration of the django-allauth INSTALLED_APPS entries.

Django's app registry is flat and frozen during ``django.setup()`` (before any
``AppConfig.ready()`` runs), so allauth's apps MUST be listed in
``settings.INSTALLED_APPS`` — no app can append other apps. But tap_auth can own
the *declaration* and the ordering rationale; ``tap/settings.py`` just spreads
``ALLAUTH_APPS`` into the list. This is the django-oscar "framework exports its
app-list, project assembles it" pattern, applied to the tap_auth integration app
(which owns the adapter, providers, policy, and URL includes; allauth stays a
peer engine, and tap_web owns the templates).

IMPORTANT: this module is imported at settings-build time, BEFORE the app
registry exists. Keep it a bare list constant — no Django model imports, no
``django.conf.settings`` access at module top — or it hits the settings-import
re-entrancy class encountered elsewhere in tap_auth.

Ordering note (enforced by where settings spreads this): allauth must come AFTER
the tap apps so tap_web wins template resolution (APP_DIRS first-match-wins) and
overrides allauth's defaults.

One allauth provider app per TAP provider TYPE, not per configured provider: the
``openid_connect`` engine backs every ``openid_connect`` provider (each addressed by
a stable ``provider_id`` natural key) and the ``github`` engine backs
``github_oauth`` (req-tap-auth-github-oauth). Both are listed unconditionally.
They must be: this list is built at settings-import time from a static constant,
while the CONFIGURED providers come from the boot profile — so gating an entry on
"is one configured" would mean a profile that adds a GitHub provider silently gets
no routes and no provider registration, which surfaces as a 404 at
``/auth/github/login/`` rather than as a configuration error. An installed
provider app with no app configured registers nothing and costs nothing.
"""

from __future__ import annotations

ALLAUTH_APPS: list[str] = [
    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    "allauth.socialaccount.providers.openid_connect",
    "allauth.socialaccount.providers.github",
]

#: allauth's OAuth / OpenID Connect authorization server (spec-tap-auth-agent-oauth-v0,
#: req-tap-auth-oauth-server). Unlike the provider apps above it IS conditional: settings
#: append it only when the boot profile's ``auth.agent_oauth`` enables the server, so an
#: install that does not declare it mounts no idp route at all (req-tap-auth-oauth-server-1).
#: It cannot come from a plugin: INSTALLED_APPS is fixed at settings import and a plugin
#: joins it only as its own AppConfig (owner ruling 2026-12-06, Q2).
AGENT_OAUTH_APP = "allauth.idp.oidc"

#: allauth's SAML provider (tap_auth/specs/spec-tap-auth-saml-v0.md). Conditional like the agent server,
#: unlike the two provider apps above: settings append it only when the boot record names a ``saml``
#: provider, so its routes mount, and python3-saml and xmlsec import, only on an instance that uses SAML
#: (owner ruling S1; req-tap-auth-saml-provider-4).
SAML_APP = "allauth.socialaccount.providers.saml"


def saml_providers_needing_xmlsec(raw_providers: object) -> list[str]:
    """The ids of the ``saml`` providers in ``raw_providers``; raise if xmlsec cannot be imported for them.

    Called at settings import (req-tap-auth-saml-dependency-4): a record that names a ``saml`` provider on an
    image where xmlsec cannot be imported stops the process, naming the provider and the reason, rather than
    failing at the first sign-in. With no ``saml`` provider nothing is imported.
    """
    ids = [
        str(entry.get("id"))
        for entry in (raw_providers if isinstance(raw_providers, list) else [])
        if isinstance(entry, dict) and entry.get("type") == "saml"
    ]
    if ids:
        try:
            import xmlsec  # noqa: F401
        except Exception as exc:  # noqa: BLE001 - any import failure is the finding.
            from django.core.exceptions import ImproperlyConfigured

            raise ImproperlyConfigured(
                f"saml provider(s) {ids} are configured, but xmlsec cannot be imported on this image "
                f"({type(exc).__name__}): SAML signatures cannot be checked (req-tap-auth-saml-dependency-4)"
            ) from None
    return ids

