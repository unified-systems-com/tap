"""The receiver class contract and the authenticator contract (req-tap-cares-receiver-class,
req-tap-cares-receiver-authenticators).

A receiver is plugin or core code that core calls once per inbound request, after the gate has
decided the request may reach it (``tap_cares.receivers.gate``). Every choice is declared in the
class's own body, and registration (``tap_cares.receivers.registry.register_receiver``) refuses a
class missing any declaration, or making both halves of a choice, naming every problem at once.

An authenticator decides who sent a request. It is handed an :class:`InboundRequest` (method,
path, headers, raw body, the receiver's config) and reports through the context exactly once:
``ctx.authenticated(...)`` or ``ctx.authn_failed(reason)``. Only the session authenticator,
``tap_auth.session``, is ever given a request's cookies: the gate removes the ``Cookie`` header
from what it hands any other authenticator (req-tap-cares-receiver-authenticators, tap#1662 review:
"forbid cookie reads by any authenticator except tap_auth.session").
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, Final
from uuid import UUID

from tap_cares.emitters.base import NO_SELF_TEST
from tap_cares.run_configuration import NO_SECRETS, NOT_CONFIGURABLE

if TYPE_CHECKING:
    from tap_cares.receivers.context import ReceptionContext

__all__ = [
    "NOT_CONFIGURABLE",
    "NO_REQUIRED_SETTINGS",
    "NO_SECRETS",
    "NO_SELF_TEST",
    "NO_SERVED_CODE",
    "UNSET",
    "Authenticator",
    "CodeIdentity",
    "InboundRequest",
    "ReceiverBase",
    "ReceiverConfig",
]


class _Sentinel:
    def __init__(self, name: str) -> None:
        self._name = name

    def __repr__(self) -> str:
        return self._name


#: ``REQUIRED_SETTINGS = NO_REQUIRED_SETTINGS``: the receiver depends on no setting outside its configuration.
NO_REQUIRED_SETTINGS: Final[Any] = _Sentinel("NO_REQUIRED_SETTINGS")

#: ``SERVED_CODE = NO_SERVED_CODE``: the receiver serves no code beyond its own class (and its protocol handler).
NO_SERVED_CODE: Final[Any] = _Sentinel("NO_SERVED_CODE")

#: The value ``required_settings`` reports for a setting that is not set.
UNSET: Final[Any] = _Sentinel("UNSET")


@dataclass(frozen=True, slots=True)
class CodeIdentity:
    """One piece of code a receiver serves: its owning app or plugin, its release and its source hash."""

    owner: str
    release: str
    source_hash: str


@dataclass(frozen=True, slots=True)
class ReceiverConfig:
    """What a receiver is given: its ids, its bound configuration revision and its envelope's data.

    Frozen; built by core for each request a serving receiver answers, from the bound revision, its
    envelope resolved then. ``secret_data`` is never printed and never persisted.
    ``required_settings`` holds the values of the settings the receiver declares it depends on as
    activation bound them, never their live values: a change to one is staged until reload, and a
    receiver reads them here, not from their source (req-tap-cares-receiver-activation-3, #1757 review).
    The configuration ids are ``None`` until activation binds a revision.
    """

    receiver_entity_id: UUID | None
    run_configuration_entity_id: UUID | None
    run_configuration_history_id: int | None
    run_configuration_version: int | None
    settings: dict[str, Any]
    secret_ref: str
    secret_data: dict[str, Any] = field(repr=False)
    required_settings: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class InboundRequest:
    """What an authenticator is handed (req-tap-cares-receiver-authenticators).

    ``headers`` are lower-cased names. For every authenticator but ``tap_auth.session`` they carry
    no ``cookie`` header, and ``session_user`` is ``None``: the session is never loaded for them
    (req-tap-cares-receiver-gate-3). For ``tap_auth.session``, ``session_user`` is a callable that
    returns the request's logged-in user.

    Its repr names the headers but never shows a header value or the body: a header may carry the
    credential, and a repr ends up in tracebacks and log lines (req-tap-cares-receiver-authenticators-4).
    """

    method: str
    path: str
    headers: Mapping[str, str] = field(repr=False)
    body: bytes = field(repr=False)
    config: ReceiverConfig | None = field(repr=False)
    session_user: Any = field(default=None, repr=False)

    def __repr__(self) -> str:
        names = sorted(str(name) for name in self.headers)
        return f"InboundRequest(method={self.method!r}, path={self.path!r}, header_names={names!r}, body=<{len(self.body)} bytes>)"


class Authenticator(ABC):
    """The base of a receiver's own authenticator, and of every core one.

    ``NAME`` is a core authenticator's registered name; a receiver's own class leaves it unset and
    is recorded by its dotted path. ``authenticate`` reports through ``ctx`` exactly once.
    """

    NAME: ClassVar[str]

    @abstractmethod
    def authenticate(self, request: InboundRequest, ctx: ReceptionContext) -> None:
        """Report ``ctx.authenticated(...)`` or ``ctx.authn_failed(reason)``, once."""


class ReceiverBase(ABC):
    """The base class every registered receiver subclasses.

    A concrete receiver declares in its own class: ``RECEIVER_VERSION``, ``PROTOCOL``,
    ``PROTOCOL_CONFIG``, ``AUTHENTICATOR``, ``ROLE``, its configuration choice (``CONFIG_SCHEMA`` +
    ``CONFIG_SCHEMA_VERSION``, or ``RUN_CONFIGURATION = NOT_CONFIGURABLE``), its secrets choice
    (``SECRET_KINDS`` or ``SECRETS = NO_SECRETS``), its self-test choice (``self_test`` or
    ``SELF_TEST = NO_SELF_TEST``), its required-settings choice (``required_settings`` or
    ``REQUIRED_SETTINGS = NO_REQUIRED_SETTINGS``), its served-code choice (``served_code`` or
    ``SERVED_CODE = NO_SERVED_CODE``) and ``LABELS``. Nothing here gives any of them a value.
    """

    RECEIVER_VERSION: ClassVar[int]
    PROTOCOL: ClassVar[str]
    PROTOCOL_CONFIG: ClassVar[dict[str, Any]]
    AUTHENTICATOR: ClassVar[str | type[Authenticator]]
    ROLE: ClassVar[str]
    LABELS: ClassVar[frozenset[str]]

    def __init__(self, config: ReceiverConfig | None) -> None:
        self.config = config

    @abstractmethod
    def handle(self, ctx: ReceptionContext) -> None:
        """Handle one authenticated request: validate the payload, write through ``ctx``, answer through ``ctx``."""
