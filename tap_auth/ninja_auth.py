"""Per-operation credential kinds for Ninja routes (tap_auth; ruling k; contract #2 section 4).

``Accepts(*kinds)`` is the one auth class a ``tap_api`` operation uses; ``tap_api`` refuses at mount any
operation whose auth is not an ``Accepts`` and reads :attr:`Accepts.credential_kinds` to register the
mount's union in :mod:`tap_auth.route_credentials`. ``SESSION`` is the default it applies.

``tap_api`` registers an exception handler for :class:`CredentialRefused` that answers ``exc.status``
with ``WWW-Authenticate: exc.challenge``, no detail, and no ``Set-Cookie``.
"""

from __future__ import annotations

from typing import Any, Final

from django.http import Http404, HttpRequest
from ninja.errors import HttpError

from tap_auth.route_credentials import CREDENTIAL_KINDS, any_explicit_credential, explicit_kind, mount_for_path

#: The challenge for a credential of a kind the operation does not accept (contract 1).
INVALID_TOKEN_CHALLENGE: Final = 'Bearer error="invalid_token"'
_INVALID_TOKEN: Final = INVALID_TOKEN_CHALLENGE


class CredentialRefused(Exception):
    """An operation refuses the request's credential (or its absence). Never carries detail."""

    def __init__(self, status: int, challenge: str) -> None:
        super().__init__(status)
        self.status = status
        self.challenge = challenge


class Accepts:
    """A Ninja auth callable accepting exactly ``kinds`` for one operation."""

    def __init__(self, *kinds: str) -> None:
        kind_set = frozenset(kinds)
        if not kind_set:
            raise ValueError("Accepts needs at least one credential kind")
        unknown = kind_set - set(CREDENTIAL_KINDS)
        if unknown:
            raise ValueError(f"unknown credential kinds: {sorted(unknown)}")
        if len(kind_set) != len(kinds):
            raise ValueError(f"a credential kind is repeated: {kinds!r}")
        self.credential_kinds: frozenset[str] = kind_set

    def __repr__(self) -> str:
        return f"Accepts({', '.join(repr(k) for k in sorted(self.credential_kinds))})"

    def __call__(self, request: HttpRequest) -> Any:
        from tap_auth.audit import record_auth_failure

        mount = mount_for_path(request.path_info)
        mount_name = mount.mount if mount is not None else ""
        credential = getattr(request, "tap_credential", None)
        explicit = explicit_kind(request, mount) is not None or any_explicit_credential(request)

        # 1. An off mount answers 404, except a session caller of an operation that accepts the session.
        if mount is not None and not mount.is_serving():
            if explicit and self.credential_kinds - {"session"}:
                raise Http404
            if not explicit and "session" not in self.credential_kinds:
                raise Http404
        # 2-3. The middleware resolved an explicit credential.
        if credential is not None:
            if credential.kind not in self.credential_kinds:
                record_auth_failure(
                    request,
                    kind=credential.kind,
                    reason="kind_not_accepted",
                    credential_handle=credential.credential_handle,
                    mount=credential.mount,
                    status=401,
                )
                raise CredentialRefused(401, _INVALID_TOKEN)
            return credential.user
        # 4. An explicit credential nothing resolved is refused, never ignored for the cookie (AM2).
        if explicit:
            raise refuse_explicit_credential(request, mount=mount_name)
        # 5. The session path.
        if "session" in self.credential_kinds:
            return _session_user(request)
        raise CredentialRefused(401, self._challenge(mount_name, mount))

    def _challenge(self, mount_name: str, mount: Any) -> str:
        if "oauth_bearer" in self.credential_kinds:
            from tap_auth.agent_tokens import bearer_challenge
            from tap_auth.origin import canonical_origin

            return bearer_challenge("missing", metadata_resource=canonical_origin() + mount_name)
        if mount is not None and mount.signed_request is not None:
            return str(mount.signed_request.challenge)
        return _INVALID_TOKEN


def has_explicit_credential(request: HttpRequest) -> bool:
    """Whether ``request`` presents any explicit credential: an ``Authorization`` header, an
    ``access_token`` query parameter, or any registered mount's signed-request header."""
    return any_explicit_credential(request)


def refuse_explicit_credential(request: HttpRequest, *, mount: str) -> CredentialRefused:
    """Audit an explicit credential that ``mount`` takes no part in and return the 401 to raise.

    For a path that serves only sessions, e.g. tap_api's ``/api/v1/`` dispatch (contract #2 M7): the
    credential is refused as ``kind_not_accepted`` and never silently replaced by the session cookie.
    """
    from tap_auth.audit import record_auth_failure

    kind = explicit_kind(request, mount_for_path(request.path_info)) or "signed_request"
    record_auth_failure(request, kind=kind, reason="kind_not_accepted", credential_handle="", mount=mount, status=401)
    return CredentialRefused(401, INVALID_TOKEN_CHALLENGE)


def _session_user(request: HttpRequest) -> Any:
    """Ninja's ``django_auth``: the logged-in user, CSRF-checked; ``None`` (Ninja's 401) when anonymous."""
    from ninja.utils import check_csrf

    if not request.user.is_authenticated:
        return None
    if check_csrf(request) is not None:
        raise HttpError(403, "CSRF check Failed")
    return request.user


#: The default every ``tap_api`` operation gets: the session only.
SESSION: Final = Accepts("session")
