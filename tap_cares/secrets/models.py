"""SecretRef and Secret value objects.

req-tap-cares-secrets-registry (spec-tap-cares-secrets.md).

SecretRef is the stable, non-secret reference shape passed through runtime
code. Secret is the rich runtime value resolved through the registry; it
carries identity, kind, description, the actual data payload, optional
operator metadata, and the source path the value was loaded from.

Both are frozen dataclasses. Secret's __repr__ deliberately omits `data` and
`metadata` so accidental logging or tracebacks cannot leak secret material.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any


@dataclass(frozen=True)
class SecretRef:
    """Non-secret reference to a runtime secret.

    Passed through capability code as a typed alternative to raw
    `scope:key` strings (req-tap-cares-secrets-registry-3).
    """

    scope: str
    key: str

    @property
    def qualified(self) -> str:
        """The fully-qualified `scope:key` string used for registry lookup."""
        return f"{self.scope}:{self.key}"

    def __str__(self) -> str:
        return self.qualified


@dataclass(frozen=True)
class Secret:
    """Resolved runtime secret.

    Carries the data payload alongside enough non-secret context for
    diagnostics and consumer validation. Construct via the loader; do not
    instantiate inline in capability code. Resolve via `resolve_secret(ref)`.

    The __repr__ omits `data` and `metadata` so a Secret accidentally
    interpolated into a log line or traceback does not leak material.
    """

    ref: SecretRef
    kind: str
    description: str
    data: Mapping[str, Any]
    metadata: Mapping[str, Any]
    source_path: Path

    def __post_init__(self) -> None:
        # A Secret built without an envelope (a test, a provider) registers its values too
        # (req-tap-cares-secrets-masker-1).
        from tap.secret_masker import register_secret_data

        register_secret_data(self.kind, self.data, source=self.ref.qualified)

    def __repr__(self) -> str:
        return f"Secret(ref={self.ref.qualified!r}, kind={self.kind!r}, source={self.source_path})"


class SecretData(Mapping[str, Any]):
    """A secret's data, read-only, whose repr and str never print a value (req-tap-cares-secrets-masker-3).

    `dict(data)` and `data[key]` read it as usual; `repr(data)`, an f-string or a test's assertion
    diff show only its keys.
    """

    __slots__ = ("_data",)

    def __init__(self, value: Mapping[str, Any]) -> None:
        self._data = MappingProxyType(dict(value))

    def __getitem__(self, key: str) -> Any:
        return self._data[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)

    def __repr__(self) -> str:
        return f"SecretData(keys={sorted(self._data)!r})"

    __str__ = __repr__


def freeze_secret_data(value: Mapping[str, Any]) -> Mapping[str, Any]:
    """Return a read-only, repr-masked view of a secret's `data`."""
    return SecretData(value)


def freeze_mapping(value: Mapping[str, Any]) -> Mapping[str, Any]:
    """Return a read-only view of `value` for storage on a Secret."""
    return MappingProxyType(dict(value))


@dataclass(frozen=True)
class SecretLoadFailure:
    """A single secret file that failed to load at startup.

    Carries only non-secret context — the source path, the qualified
    ``scope:key`` when determinable, a redacted structural reason, and the
    file's ``required_for_boot`` flag. The loader records these instead of
    raising so a malformed file degrades the instance rather than crash-looping
    startup (req-tap-cares-secrets-resilient-load). Readers: the ``tap_health``
    secrets probe, the ``tap_cares`` system check, and boot.
    """

    path: str
    reason: str
    required_for_boot: bool
    qualified: str | None = None
