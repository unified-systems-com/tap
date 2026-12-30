"""The boot settings a flag, the environment or the record can set (req-boot-variable-resolution).

One table of every scalar setting on the ladder, and the flag layer above it. A setting's value is
resolved by ``tap.preboot.resolve_var``: a flag over the environment over the boot record. This
module is the declaration half: which settings exist, what reads each one, what each may be set
to, and which flags a command accepts.

A flag reaches only the process it is given to. So a flag is accepted only by the command that
reads the setting, and refused everywhere else with a message that names the layer to use instead:

- a setting the **running server** reads (``web``, ``ai``, ``api``, ``auth.agent_oauth``) takes no flag at all. A flag
  on ``manage.py boot`` would change what the boot checks and leave every web worker reading the
  old value, which is the divergence the ladder exists to prevent (owner ruling 2026-12-13, Q88b);
- a setting the **pre-boot stage** reads is set on ``python -m tap.preboot``;
- a setting the **boot** reads is set on ``manage.py boot``.

The generic flag is ``--set <section>.<key>=<value>``, repeatable (Q88a). Two settings keep the
named flag they already had (``--profile``, ``--collections``) and take no ``--set``.

Standard library only: the pre-boot stage imports it before Django or any plugin exists.

Spec: specs/spec-tap-boot-v0.md (`req-boot-variable-resolution`).
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

#: The provenance of a value a flag supplied.
SOURCE_FLAG: Final = "flag"

#: What reads a setting, which decides where a flag for it is accepted.
READ_BY_PREBOOT: Final = "preboot"
READ_BY_BOOT: Final = "boot"
READ_BY_SERVER: Final = "server"

_TRUE_WORDS: Final = ("true", "1", "yes", "on")
_FALSE_WORDS: Final = ("false", "0", "no", "off")
#: The spellings a boolean flag may use. A flag is typed by a person at a prompt, so a word that
#: is neither is refused, never read as false.
BOOL_WORDS: Final = (*_TRUE_WORDS, *_FALSE_WORDS)


def bool_word(raw: str) -> bool | None:
    """The boolean a word means, case and surrounding space ignored, or None when it is not a boolean word."""
    text = raw.strip().lower()
    if text in _TRUE_WORDS:
        return True
    if text in _FALSE_WORDS:
        return False
    return None


_COMMAND: Final = {READ_BY_PREBOOT: "python -m tap.preboot", READ_BY_BOOT: "manage.py boot"}

FlagKey = tuple[str, str]


class BootFlagError(ValueError):
    """A flag the command will not accept. The message says which layer sets the value instead."""


@dataclass(frozen=True)
class BootSetting:
    """One scalar boot setting on the ladder."""

    section: str
    key: str
    read_by: str
    #: The values it may take, lower case. Empty means free text.
    values: tuple[str, ...] = ()
    #: The named flag that is this setting's flag layer; such a setting takes no ``--set``.
    named_flag: str = ""
    #: An environment name that predates the one rule and is kept (``TAP_BOOT_PROFILE``).
    env_override: str = ""
    #: False for a setting that selects the record, or describes one launch and not the installation.
    in_record: bool = True
    #: The record's own path, where it is not the key with ``__`` read as a dot (``web.branding.glyph.plugin``).
    record_path: str = ""

    @property
    def name(self) -> str:
        return f"{self.section}.{self.key}"

    @property
    def record(self) -> str:
        """Where the boot record holds it, as a dotted path."""
        return self.record_path or self.name.replace("__", ".")

    @property
    def env(self) -> str:
        return self.env_override or f"TAP_BOOT_{self.section.upper()}__{self.key.upper()}"


#: Every scalar setting on the ladder. A setting missing from this table can still be resolved
#: from the environment and the record, but no flag is accepted for it.
SETTINGS: Final[tuple[BootSetting, ...]] = (
    BootSetting(
        "boot", "profile", READ_BY_BOOT, named_flag="--profile", env_override="TAP_BOOT_PROFILE", in_record=False
    ),
    BootSetting("install", "snapshot_before_migrate", READ_BY_PREBOOT, values=BOOL_WORDS),
    BootSetting("install", "schema_from_models", READ_BY_PREBOOT, values=BOOL_WORDS),
    BootSetting("install", "offline", READ_BY_PREBOOT, values=BOOL_WORDS),
    BootSetting("population", "collector_preflight", READ_BY_BOOT, values=BOOL_WORDS),
    SETTING_ON_FAILURE := BootSetting("population", "on_failure", READ_BY_BOOT, values=("abort", "continue")),
    BootSetting(
        "population",
        "collections",
        READ_BY_BOOT,
        values=("run", "defer", "only"),
        named_flag="--collections",
        in_record=False,
    ),
    BootSetting("web", "landing_entity_id", READ_BY_SERVER),
    BootSetting("web", "landing_slug", READ_BY_SERVER),
    BootSetting("web", "branding__name", READ_BY_SERVER),
    BootSetting("web", "branding__glyph_plugin", READ_BY_SERVER, record_path="web.branding.glyph.plugin"),
    BootSetting("web", "branding__glyph_path", READ_BY_SERVER, record_path="web.branding.glyph.path"),
    BootSetting("web", "django_admin_enabled", READ_BY_SERVER, values=BOOL_WORDS),
    BootSetting("ai", "bounds__requests_per_window", READ_BY_SERVER),
    BootSetting("ai", "bounds__window_seconds", READ_BY_SERVER),
    BootSetting("ai", "bounds__concurrent_calls", READ_BY_SERVER),
    BootSetting("ai", "bounds__statement_timeout_ms", READ_BY_SERVER),
    BootSetting("api", "routes", READ_BY_SERVER),
    BootSetting("auth", "agent_oauth__enabled", READ_BY_SERVER, values=BOOL_WORDS),
    BootSetting("auth", "agent_oauth__access_token_lifetime_seconds", READ_BY_SERVER),
    BootSetting("auth", "agent_oauth__refresh_token_lifetime_seconds", READ_BY_SERVER),
    BootSetting("auth", "agent_oauth__signing_key_ref", READ_BY_SERVER),
)

_BY_KEY: Final[dict[FlagKey, BootSetting]] = {(s.section, s.key): s for s in SETTINGS}
_BY_RECORD_PATH: Final[dict[str, BootSetting]] = {s.record: s for s in SETTINGS}


def setting(section: str, key: str) -> BootSetting | None:
    """The declared setting, or None for a key this table does not list."""
    return _BY_KEY.get((section, key))


def env_name(section: str, key: str) -> str:
    """The environment name of a setting: the one rule, or the kept name of a setting that predates it."""
    declared = setting(section, key)
    return declared.env if declared is not None else f"TAP_BOOT_{section.upper()}__{key.upper()}"


def value_problem(declared: BootSetting, raw: str) -> str | None:
    """Why ``raw`` is not a value ``declared`` may take, or None when it is."""
    if declared.values and raw.strip().lower() not in declared.values:
        return f"{raw!r} is not one of {', '.join(declared.values)}"
    return None


# --- The flag layer -----------------------------------------------------------------------------

# The flags in force for this process. A boot is one process running one command, so the command
# puts its parsed flags in force for its whole run and every `resolve_var` call below it sees them.
_in_force: dict[FlagKey, str] = {}


def flag_value(section: str, key: str) -> str | None:
    """The value a flag in force gives this setting, or None."""
    return _in_force.get((section, key))


@contextmanager
def flags_in_force(flags: Mapping[FlagKey, str]) -> Iterator[None]:
    """Put ``flags`` in force for the body, and restore what was in force before on the way out."""
    global _in_force
    before = _in_force
    _in_force = dict(flags)
    try:
        yield
    finally:
        _in_force = before


def _where(declared: BootSetting) -> str:
    record = f", or in the record as {declared.record}" if declared.in_record else ""
    return f"set {declared.env} in the environment{record}"


def parse_set_flags(pairs: Sequence[str], *, command: str) -> dict[FlagKey, str]:
    """The ``--set section.key=value`` flags of one command, checked; raises `BootFlagError`.

    ``command`` is `READ_BY_PREBOOT` or `READ_BY_BOOT`: the stage the flags were given to. A flag
    is accepted only for a declared setting that stage reads. Every refusal is made before anything
    runs, so a refused flag changes nothing and reaches no record.
    """
    flags: dict[FlagKey, str] = {}
    for pair in pairs:
        name, equals, value = pair.partition("=")
        section, dot, rest = name.strip().partition(".")
        if not equals or not dot or not section or not rest:
            raise BootFlagError(f"--set {pair!r}: expected <section>.<key>=<value>")
        # The record's own path is accepted: `ai.bounds.window_seconds` is the key `bounds__window_seconds`.
        declared = setting(section, rest) or _BY_RECORD_PATH.get(name.strip())
        if declared is None:
            settable = ", ".join(s.name for s in SETTINGS if s.read_by == command and not s.named_flag)
            raise BootFlagError(f"--set {name.strip()}: not a boot setting. {_COMMAND[command]} can set: {settable}.")
        if declared.named_flag:
            raise BootFlagError(f"--set {declared.name}: this setting has its own flag, {declared.named_flag}.")
        if declared.read_by == READ_BY_SERVER:
            raise BootFlagError(
                f"--set {declared.name}: the running server reads this setting, and a flag reaches only "
                f"this command. To change it, {_where(declared)}."
            )
        if declared.read_by != command:
            raise BootFlagError(
                f"--set {declared.name}: {_COMMAND[declared.read_by]} reads this setting, not "
                f"{_COMMAND[command]}. Give the flag to that command, or {_where(declared)}."
            )
        if not value.strip():
            raise BootFlagError(f"--set {declared.name}: no value given")
        problem = value_problem(declared, value)
        if problem:
            raise BootFlagError(f"--set {declared.name}: {problem}")
        key = (declared.section, declared.key)
        if key in flags and flags[key] != value.strip():
            raise BootFlagError(f"--set {declared.name}: given twice with different values")
        flags[key] = value.strip()
    return flags


# --- The hand-off from pre-boot to the boot ------------------------------------------------------

#: Where pre-boot leaves the settings it resolved, for `manage.py boot` to record. It sits beside
#: the persisted plugin set (``/run/tap/plugins``) in the container's own writable layer, so it is
#: per-container and rewritten by every pre-boot run.
PREBOOT_RESOLVED_FILE_DEFAULT: Final = "/run/tap/preboot-resolved.json"


def preboot_resolved_path() -> Path:
    """The hand-off file: ``TAP_PREBOOT_RESOLVED_FILE``, else `PREBOOT_RESOLVED_FILE_DEFAULT`."""
    return Path(os.environ.get("TAP_PREBOOT_RESOLVED_FILE") or PREBOOT_RESOLVED_FILE_DEFAULT)


def write_preboot_resolved(profile_id: str, entries: Sequence[Mapping[str, Any]]) -> Path:
    """Write the settings pre-boot resolved for ``profile_id``, each ``{section, key, value, source}``; return the path.

    Pre-boot runs before Django, so it cannot write the boot run record itself. The boot that
    follows reads this file and records each entry in the run record's ``variables``
    (`req-boot-offline-recorded`). The profile id rides along so a boot of another record does not
    record this one's values. Written to a temporary file and renamed, so a reader never sees half
    of it. Raises `OSError` when the directory cannot be written.
    """
    path = preboot_resolved_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps({"profile": profile_id, "settings": [dict(e) for e in entries]}, sort_keys=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".preboot-resolved.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(body)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path


def read_preboot_resolved() -> tuple[str, list[dict[str, Any]]] | None:
    """The profile id and the entries pre-boot handed on, or None when there is no hand-off file.

    Read once: a well-formed hand-off is deleted as it is read, so it speaks only for the boot that
    follows the pre-boot that wrote it. A later boot with no fresh pre-boot finds none and records
    nothing, rather than an earlier launch's value and source.

    Raises `ValueError` for a file that is not ``{profile, settings}`` with a list of
    ``{section, key, value, source}`` objects, so a damaged hand-off is refused rather than
    recorded as something it is not, and is left in place to be looked at.
    """
    path = preboot_resolved_path()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    data = json.loads(raw)
    fields = {"section", "key", "value", "source"}
    if (
        not isinstance(data, dict)
        or set(data) != {"profile", "settings"}
        or not isinstance(data["profile"], str)
        or not isinstance(data["settings"], list)
        or not all(isinstance(e, dict) and set(e) == fields for e in data["settings"])
    ):
        raise ValueError(f"{path}: not a pre-boot hand-off of {{profile, settings: [{{section, key, value, source}}]}}")
    path.unlink()
    return data["profile"], data["settings"]
