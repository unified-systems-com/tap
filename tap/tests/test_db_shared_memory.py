"""The db container's shared memory (req-tap-serving-db-shared-memory).

Docker gives a container a 64MB /dev/shm unless the service declares one, and PostgreSQL's dynamic shared
memory lives there; the base compose file declares 1GB with an environment override, and no overlay
shrinks it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

_REPO_ROOT = Path(__file__).resolve().parents[2]
_OVERLAYS = ("docker-compose.ci.yml", "docker-compose.codespaces.yml", "docker-compose.build.yml")


def _db(name: str) -> dict[str, Any]:
    compose = yaml.safe_load((_REPO_ROOT / name).read_text())
    db: dict[str, Any] = (compose.get("services") or {}).get("db") or {}
    return db


@pytest.mark.spec("req-tap-serving-db-shared-memory-1")
def test_the_db_service_defaults_to_one_gigabyte_of_shared_memory() -> None:
    assert _db("docker-compose.yml").get("shm_size") == "${TAP_DB_SHM_SIZE:-1g}"


@pytest.mark.spec("req-tap-serving-db-shared-memory-2")
@pytest.mark.parametrize("overlay", _OVERLAYS)
def test_no_overlay_sets_its_own_shared_memory(overlay: str) -> None:
    assert "shm_size" not in _db(overlay)
