"""The environment variable registry and its guard (req-tap-backup-env)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tap import env_registry
from tap.guards import env_registry as guard


def test_every_class_is_one_of_five() -> None:
    assert set(env_registry.REGISTRY.values()) <= {"setting", "wiring", "secret", "minted", "runtime"}


def test_registered_and_not_environment_do_not_overlap() -> None:
    assert not set(env_registry.REGISTRY) & set(env_registry.NOT_ENVIRONMENT)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("TAP_BOOT_PROFILE", "setting"),
        ("TAP_FILES_ROOT", "wiring"),
        ("DATABASE_URL", "wiring"),
        ("SECRET_KEY", "secret"),
        ("TAP_SEARCH_READONLY_PASSWORD", "minted"),
        ("TAP_BACKUP_PASSWORD", "runtime"),
        ("TAP_BACKUP_DIR", "runtime"),
        ("TAP_BOOT_INSTALL__SNAPSHOT_BEFORE_MIGRATE", "setting"),
        ("TAP_NOT_A_REAL_VARIABLE", None),
    ],
)
def test_classify(name: str, expected: str | None) -> None:
    assert env_registry.classify(name) == expected


def test_unregistered_names_only_lookalikes() -> None:
    environ = {"TAP_NEW_THING": "1", "DJANGO_NEW": "1", "POSTGRES_NEW": "1", "HOME": "/x", "TAP_BASE_URL": "u"}
    assert env_registry.unregistered(environ) == ["DJANGO_NEW", "POSTGRES_NEW", "TAP_NEW_THING"]


@pytest.mark.spec("req-tap-backup-env-3")
def test_guard_names_an_unregistered_read(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    root = tmp_path / "repo"
    (root / "tap").mkdir(parents=True)
    source = root / "tap" / "reader.py"
    source.write_text(
        'import os\nVALUE = os.environ.get("TAP_UNREGISTERED_CANARY")\nPREFIX = "TAP_BOOT_"\nOK = os.environ.get("TAP_BASE_URL")\n',
        encoding="utf-8",
    )
    (root / "docker").mkdir()
    (root / "docker" / "entrypoint.sh").write_text(
        'echo "${TAP_SHELL_CANARY:-}"\n# ${TAP_COMMENTED}\n', encoding="utf-8"
    )
    monkeypatch.setattr(guard, "REPO_ROOT", root)
    assert guard.unregistered_references() == [
        "tap/reader.py:2: TAP_UNREGISTERED_CANARY",
        "docker/entrypoint.sh:1: TAP_SHELL_CANARY",
    ]


@pytest.mark.spec("req-tap-backup-env-3")
def test_guard_holds_on_this_tree() -> None:
    assert guard.unregistered_references() == []


@pytest.mark.spec("req-tap-backup-env-3")
def test_guard_names_a_compose_pass_through(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    root = tmp_path / "repo"
    (root / "tap").mkdir(parents=True)
    (root / "docker-compose.yml").write_text(
        "services:\n"
        "  web:\n"
        "    environment:\n"
        "      - TAP_PASSTHROUGH_CANARY\n"
        "      - TAP_BASE_URL=http://x\n"
        "  worker:\n"
        "    environment: !override\n"
        "      TAP_MAPPING_CANARY: '1'\n"
        "    ports: !reset []\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(guard, "REPO_ROOT", root)
    assert guard.unregistered_references() == [
        "docker-compose.yml:0: TAP_PASSTHROUGH_CANARY",
        "docker-compose.yml:0: TAP_MAPPING_CANARY",
    ]


@pytest.mark.spec("req-tap-backup-env-3")
def test_guard_fails_on_a_compose_file_it_cannot_read(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    root = tmp_path / "repo"
    (root / "tap").mkdir(parents=True)
    (root / "docker-compose.yml").write_text("services: [unclosed\n", encoding="utf-8")
    monkeypatch.setattr(guard, "REPO_ROOT", root)
    assert guard.unregistered_references() == ["docker-compose.yml:0: <unreadable compose file: ParserError>"]
