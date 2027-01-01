"""CollectorConfig — per-run configuration passed to a collector class.

req-tap-cares-collector-config (spec-tap-cares-collector.md).

The two ids the task receives, and the run configuration the task body read at run start
(req-tap-cares-runconfig-delivery): its entity id, the exact history row read (the pin), its
version for display, its validated settings and its secret reference. Every run has a
configuration, so none of these is optional. Frozen so a collector cannot mutate its config
mid-run, and JSON-safe (`to_dict` / `from_dict`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID


@dataclass(frozen=True, slots=True)
class CollectorConfig:
    collector_entity_id: UUID
    collection_job_entity_id: UUID
    run_configuration_entity_id: UUID
    run_configuration_history_id: int
    run_configuration_version: int
    settings: dict[str, Any]  # {} when the configuration is not_configurable
    secret_ref: str  # "" when the configuration names none
    # The configuration's dimension stamp at the pinned revision, dimension id to value. Core
    # applies it in the importer (req-tap-cares-runconfig-stamp-dimensions); a collector that
    # changes its copy changes nothing, and a different one is refused by the run's write scope.
    stamp_dimensions: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "collector_entity_id": str(self.collector_entity_id),
            "collection_job_entity_id": str(self.collection_job_entity_id),
            "run_configuration_entity_id": str(self.run_configuration_entity_id),
            "run_configuration_history_id": self.run_configuration_history_id,
            "run_configuration_version": self.run_configuration_version,
            "settings": self.settings,
            "secret_ref": self.secret_ref,
            "stamp_dimensions": dict(self.stamp_dimensions),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CollectorConfig:
        return cls(
            collector_entity_id=UUID(str(data["collector_entity_id"])),
            collection_job_entity_id=UUID(str(data["collection_job_entity_id"])),
            run_configuration_entity_id=UUID(str(data["run_configuration_entity_id"])),
            run_configuration_history_id=int(data["run_configuration_history_id"]),
            run_configuration_version=int(data["run_configuration_version"]),
            settings=dict(data["settings"]),
            secret_ref=str(data["secret_ref"]),
            stamp_dimensions=dict(data.get("stamp_dimensions") or {}),
        )
