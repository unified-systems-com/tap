"""Environment registry guard — `req-tap-backup-env` (`-env-3`).

Every environment variable TAP reads is registered in `tap/env_registry.py` with one class, so a full
backup knows which variables to capture, which to leave out, and which to refuse. This guard holds the
registry complete: a name that looks like TAP's (``TAP_*``, ``DJANGO_*``, ``POSTGRES_*``, or a name
Django or the database reads) used as a whole string literal in core Python, or referenced as
``$NAME`` / ``${NAME}`` in a compose file or the entrypoint, or named in a compose service's
``environment`` block, must be registered, or listed in
``NOT_ENVIRONMENT`` with the reason it is not a variable.

The scan is of string literals, not only ``os.environ`` calls, because TAP reads many variables
through a helper or a module constant (``_env_flag("TAP_...")``, ``_ENV_ROOT = "TAP_LOG_LEVEL"``).
Tests and `_dev-plugins` are out of scope; plugins live in their own repositories.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from tap.env_registry import NOT_ENVIRONMENT, classify, looks_like_taps
from tap.guards.base import REPO_ROOT, Guard
from tap.source_scan import is_excluded_dir

#: A whole variable name; a literal ending in ``_`` is a prefix (``"TAP_BOOT_"``), not a variable.
_NAME = re.compile(r"^[A-Z][A-Z0-9_]*[A-Z0-9]$")
_SHELL_REF = re.compile(r"\$\{?([A-Z][A-Z0-9_]*)")
_SHELL_SOURCES = ("docker/entrypoint.sh",)
_COMPOSE_GLOB = "docker-compose*.yml"


def _core_python_files() -> list[Path]:
    """Non-test Python under ``tap/`` and every ``tap_*`` app."""
    roots = [REPO_ROOT / "tap", *sorted(p for p in REPO_ROOT.glob("tap_*") if p.is_dir())]
    files: list[Path] = []
    for root in roots:
        for path in root.rglob("*.py"):
            rel = path.relative_to(REPO_ROOT)
            if is_excluded_dir(rel, extra=frozenset({"_dev-plugins"})) or "tests" in rel.parts:
                continue
            files.append(path)
    return sorted(files)


def _python_names(path: Path) -> list[tuple[int, str]]:
    """Every whole string literal in ``path`` that looks like a variable TAP could read."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError:
        return []
    return [
        (node.lineno, node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and _NAME.match(node.value)
        and looks_like_taps(node.value)
    ]


def _shell_names(path: Path) -> list[tuple[int, str]]:
    """Every ``$NAME`` / ``${NAME}`` reference in a compose file or shell script that looks like TAP's."""
    found: list[tuple[int, str]] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if line.lstrip().startswith("#"):
            continue
        found.extend((lineno, name) for name in _SHELL_REF.findall(line) if looks_like_taps(name))
    return found


def _compose_environment_names(path: Path) -> list[tuple[int, str]]:
    """Names a compose file passes through or sets in a service's ``environment`` (list or mapping).

    A bare list entry (``- TAP_X``) passes the host's value through with no ``$`` reference, so the
    ``${...}`` scan alone would miss it. Line numbers are not kept by the YAML parser: 0 stands for
    "the file's environment blocks".
    """
    import yaml

    class _ComposeLoader(yaml.SafeLoader):
        """Safe YAML that reads Compose's own tags (``!reset``, ``!override``) as their plain values."""

    def _untagged(loader: yaml.SafeLoader, _suffix: str, node: yaml.Node) -> object:
        if isinstance(node, yaml.MappingNode):
            return loader.construct_mapping(node)
        if isinstance(node, yaml.SequenceNode):
            return loader.construct_sequence(node)
        return loader.construct_scalar(node)  # type: ignore[arg-type]

    _ComposeLoader.add_multi_constructor("!", _untagged)
    try:
        document = yaml.load(path.read_text(encoding="utf-8"), Loader=_ComposeLoader) or {}  # nosec B506 — a SafeLoader subclass
    except yaml.YAMLError as exc:
        # A file the guard cannot read is a failure, never a silent pass: its environment is unchecked.
        return [(0, f"<unreadable compose file: {type(exc).__name__}>")]
    services = document.get("services") if isinstance(document, dict) else None
    names: list[tuple[int, str]] = []
    for service in (services or {}).values():
        environment = service.get("environment") if isinstance(service, dict) else None
        if isinstance(environment, dict):
            entries = [str(key) for key in environment]
        elif isinstance(environment, list):
            entries = [str(item).split("=", 1)[0] for item in environment]
        else:
            entries = []
        names.extend((0, name) for name in entries if _NAME.match(name) and looks_like_taps(name))
    return names


def unregistered_references() -> list[str]:
    """``<file>:<line>: <NAME>`` for every reference to an unregistered name."""
    sources: list[tuple[Path, list[tuple[int, str]]]] = [(p, _python_names(p)) for p in _core_python_files()]
    shell = [REPO_ROOT / s for s in _SHELL_SOURCES] + sorted(REPO_ROOT.glob(_COMPOSE_GLOB))
    sources.extend((p, _shell_names(p)) for p in shell if p.is_file())
    sources.extend((p, _compose_environment_names(p)) for p in sorted(REPO_ROOT.glob(_COMPOSE_GLOB)) if p.is_file())
    return [
        f"{path.relative_to(REPO_ROOT).as_posix()}:{lineno}: {name}"
        for path, names in sources
        for lineno, name in names
        if name.startswith("<unreadable") or (classify(name) is None and name not in NOT_ENVIRONMENT)
    ]


class EnvRegistryGuard(Guard):
    slug = "env-registry"
    map_row = "Environment variable registry"
    rid = "req-tap-backup-env"
    description = (
        "Every environment variable TAP reads is registered in tap/env_registry.py with one class (setting, "
        "wiring, secret, minted, runtime), so a full backup captures exactly what a restore needs and never a "
        "credential it should not. An unregistered name read in core Python, compose or the entrypoint fails."
    )

    def check(self) -> None:
        """Fail on any reference to a name that looks like TAP's and is not registered.

        TAP-IMPLEMENTS: req-tap-backup-env@d06f681e615e/652456fd80f6 (enforcement) — every variable TAP reads is
            registered with one class; a read of an unregistered name fails the guard suite, naming the file and line.
        """
        violations = unregistered_references()
        assert not violations, (  # nosec B101
            f"Environment variables read but not registered ({len(violations)}):\n  "
            + "\n  ".join(violations)
            + "\n\nRegister each in tap/env_registry.py REGISTRY with its class (setting, wiring, secret, minted, "
            "runtime), or, if the literal is not an environment variable, in NOT_ENVIRONMENT with the reason "
            "(req-tap-backup-env-3)."
        )
