"""Which configuration a run uses, the revision it reads at start, and the code that ran.

Spec: tap_cares/specs/spec-tap-cares-run-configuration.md (req-tap-cares-runconfig-selection,
-delivery, -traceability) and tap_cares/specs/spec-tap-cares-collector.md
(req-tap-cares-collector-version, Issue# 1307 - tap).

- `select_configuration` is `run_collection`'s choice (-selection-2): the one configuration of a
  component that has exactly one, the named one when it configures that component, and a refusal
  otherwise. Nothing is ever chosen silently between two.
- `take_snapshot` is the task body's run-start read (-delivery rules 1 to 5): under the
  configuration's row lock it reads the row, checks it against the component's current
  declaration, and pins the exact history row read. The lock is released when it returns, before
  any plugin code runs (-delivery-7).
- `code_identity` is what the task body records about the collector code it loaded
  (req-tap-cares-collector-version rules 1 to 4).
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.metadata
import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from tap_cares.run_configuration import validation_errors

if TYPE_CHECKING:
    from tap_cares.models import Collector, RunConfiguration


class RunConfigurationSelectionError(ValueError):
    """A run could not be given a configuration; refused before any write."""


class RunConfigurationRefusedAtStart(RuntimeError):
    """The configuration read at run start cannot be run as it stands."""


def configurations_of(collector: Collector) -> list[RunConfiguration]:
    """The live configurations whose live CONFIGURES edge points at `collector`."""
    from tap_cares.models import RunConfiguration
    from tap_grid.models import Edge

    return cast(
        "list[RunConfiguration]",
        list(
            RunConfiguration.objects.filter(
                entity__deleted_at__isnull=True,
                entity_id__in=Edge.objects.filter(  # type: ignore[misc]  # django-stubs types the manager as the history one
                    to_entity_id=collector.entity_id, edge_type="CONFIGURES", entity__deleted_at__isnull=True
                ).values("from_entity_id"),
            ).order_by("entity_id")
        ),
    )


def select_configuration(
    collector: Collector, run_configuration: RunConfiguration | uuid.UUID | str | None
) -> RunConfiguration:
    """The configuration this run uses (req-tap-cares-runconfig-selection-2)."""
    configured = configurations_of(collector)
    label = collector.collector_registry
    if run_configuration is None:
        if len(configured) == 1:
            return configured[0]
        if not configured:
            raise RunConfigurationSelectionError(
                f"{label} has no run configuration, so it cannot run; a configurable collector needs one "
                "created, a not-configurable one gets its own from its plugin's seed "
                "(req-tap-cares-runconfig-selection-2)"
            )
        raise RunConfigurationSelectionError(
            f"{label} has {len(configured)} run configurations; name the one to run "
            f"({', '.join(str(c.entity_id) for c in configured)}) (req-tap-cares-runconfig-selection-2)"
        )
    wanted = str(getattr(run_configuration, "entity_id", run_configuration))
    for config in configured:
        if str(config.entity_id) == wanted:
            return config
    raise RunConfigurationSelectionError(
        f"run configuration {wanted} does not configure {label}, or is retired (req-tap-cares-runconfig-selection-2)"
    )


@dataclass(frozen=True, slots=True)
class RunSnapshot:
    """One coherent read of a configuration at run start (req-tap-cares-runconfig-delivery)."""

    entity_id: uuid.UUID
    history_id: int
    version: int
    settings: dict[str, Any]
    secret_ref: str


def take_snapshot(config_entity_id: uuid.UUID | str, collector: Collector) -> RunSnapshot:
    """Lock, read, check and pin the configuration a run is about to use.

    Refuses (RunConfigurationRefusedAtStart) a configuration that is retired, no longer configures
    `collector`, contradicts the collector's current declaration (-mode-switch-2,
    -seed-guard-4), or whose settings do not validate. A configuration stored at an older schema
    version is refused until the run-time migration (req-tap-cares-runconfig-schema-migration)
    is built.
    """
    from django.db import transaction

    from tap_cares.models import RunConfiguration
    from tap_cares.run_configuration_consistency import component_of
    from tap_grid.models import Entity

    config_id = uuid.UUID(str(config_entity_id))
    with transaction.atomic():
        locked = Entity.objects.select_for_update(no_key=True).filter(pk=config_id).first()
        if locked is None or locked.deleted_at is not None:
            raise RunConfigurationRefusedAtStart(f"run configuration {config_id} is retired or missing")
        config = cast("RunConfiguration", RunConfiguration.objects.get(entity_id=config_id))
        component = component_of(config)
        if component is None or component.entity_id != collector.entity_id:
            raise RunConfigurationRefusedAtStart(
                f"run configuration {config_id} no longer configures {collector.collector_registry}"
            )
        declaration = component.declaration
        if declaration is None:
            raise RunConfigurationRefusedAtStart(
                f"{collector.collector_registry}'s run configuration cannot be checked: {component.problem}"
            )
        if config.configurability != declaration.configurability:
            raise RunConfigurationRefusedAtStart(
                f"run configuration {config_id} is {config.configurability} but {component.registry_key} "
                f"declares {declaration.configurability} (req-tap-cares-runconfig-mode-switch-2)"
            )
        settings: dict[str, Any] = dict(config.settings or {})
        if declaration.configurable:
            stored_version = config.schema_version or 0
            if stored_version != declaration.schema_version:
                # Writing the migrated revision under this lock is -schema-migration's and not
                # built; running migrated settings against the stored row's pin would break
                # -delivery-5, so the run is refused, loudly, instead.
                raise RunConfigurationRefusedAtStart(
                    f"run configuration {config_id} is at schema version {stored_version} and "
                    f"{component.registry_key} is at {declaration.schema_version}; the run-time migration "
                    "(req-tap-cares-runconfig-schema-migration) is not built yet, so save the configuration "
                    "again from the editor to bring it to the current version"
                )
            problems = validation_errors(declaration, settings)
            if problems:
                raise RunConfigurationRefusedAtStart(
                    f"run configuration {config_id}'s settings do not validate: "
                    + "; ".join(f"settings.{p}: {m}" if p else m for p, m in problems)
                )
        history = RunConfiguration.history.model.objects.filter(entity_id=config_id).order_by("-history_id")
        row = history.values_list("history_id", flat=True).first()
        if row is None:
            raise RunConfigurationRefusedAtStart(f"run configuration {config_id} has no history row to pin")
        return RunSnapshot(config_id, int(row), int(locked.version), settings, config.secret_ref or "")


def code_identity(cls: type, registry_key: str) -> dict[str, Any]:
    """What a run records about the collector code it loaded (req-tap-cares-collector-version).

    Rule 1: `COLLECTOR_VERSION` from the class's own body only. Rule 2: the plugin's slug (the
    registry scope), its manifest's release and its PEP 610 commit. Rule 4: the source hash.
    Nothing here fails a run; a value that cannot be read is left empty.
    """
    own = cls.__dict__.get("COLLECTOR_VERSION")
    version = own if isinstance(own, int) and not isinstance(own, bool) and own >= 1 else None
    slug = registry_key.split(":", 1)[0]
    release, commit = _plugin_build(slug)
    return {
        "collector_version": version,
        "plugin_slug": slug,
        "plugin_release": release,
        "plugin_commit": commit,
        "source_hash": source_hash(cls),
    }


def _plugin_build(slug: str) -> tuple[str, str]:
    from tap_plugins.seeding import PluginNotFound, resolve_tap_plugin

    try:
        plugin = resolve_tap_plugin(slug)
    except PluginNotFound:
        return "", ""
    release = str(getattr(plugin.manifest, "plugin_version", "") or "")
    commit = ""
    try:
        from tap.plugin_identity import dist_name_for_slug, installed_plugin_dist_name
        from tap.preboot import direct_url_vcs_rev

        dist = importlib.metadata.distribution(installed_plugin_dist_name(slug) or dist_name_for_slug(slug))
        raw = dist.read_text("direct_url.json")
        if raw:
            commit = str(direct_url_vcs_rev(json.loads(raw)) or "")
    except Exception:
        commit = ""
    return release, commit[:64]


_SKIP_DIRS = {"__pycache__"}
_SKIP_SUFFIXES = {".pyc", ".pyo", ".log", ".tmp"}


def source_hash(cls: type) -> str:
    """SHA-256 over the collector's source (req-tap-cares-collector-version rule 4); "" if unreadable.

    The package directory holding the class's module when that module is part of a package,
    otherwise the module's one file. Bytecode, caches and run output are excluded.
    """
    try:
        module = importlib.import_module(cls.__module__)
        path = Path(module.__file__ or "")
        root = path.parent if module.__package__ and path.parent.joinpath("__init__.py").exists() else path
        files = [root] if root.is_file() else sorted(p for p in root.rglob("*") if p.is_file())
        pairs = []
        for f in files:
            rel = f.name if root.is_file() else f.relative_to(root).as_posix()
            if _SKIP_DIRS & set(Path(rel).parts) or f.suffix in _SKIP_SUFFIXES:
                continue
            pairs.append(f"{rel}\0{hashlib.sha256(f.read_bytes()).hexdigest()}")
        return hashlib.sha256("\n".join(sorted(pairs)).encode()).hexdigest()
    except Exception:
        return ""
