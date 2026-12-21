"""The shared pg_dump primitive and the pre-migrate snapshot on it (req-tap-backup-database, req-boot-snapshot).

The snapshot tests pin the pre-migrate snapshot's output and failure behaviour, so moving it onto the
shared primitive is shown to change neither: the same file name and format, the same table of contents
check, and the same refusal messages.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest
from django.db import connection

from tap import preboot
from tap.guards.base import REPO_ROOT

pytestmark = pytest.mark.django_db


def _test_database_url() -> str:
    """``DATABASE_URL`` pointed at the test run's own database, so a dump never reads the dev database."""
    import os

    parts = urlsplit(os.environ["DATABASE_URL"])
    return urlunsplit(parts._replace(path="/" + connection.settings_dict["NAME"]))


@pytest.mark.spec("req-boot-snapshot-3")
def test_snapshot_writes_a_verified_custom_dump(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DATABASE_URL", _test_database_url())
    monkeypatch.setenv("TAP_SNAPSHOT_DIR", str(tmp_path / "snaps"))
    path = preboot._take_snapshot()
    assert path.parent == tmp_path / "snaps"
    assert re.fullmatch(r"pre-migrate-\d{8}T\d{6}Z\.dump", path.name)
    assert path.read_bytes()[:5] == b"PGDMP"  # custom format
    listing = subprocess.run(["pg_restore", "--list", str(path)], capture_output=True, text=True, check=True)
    assert "TABLE DATA" in listing.stdout


@pytest.mark.spec("req-boot-snapshot-3")
def test_snapshot_refuses_without_database_url(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("TAP_SNAPSHOT_DIR", str(tmp_path))
    with pytest.raises(preboot.PrebootError, match=r"^snapshot: DATABASE_URL is not set$"):
        preboot._take_snapshot()


@pytest.mark.spec("req-boot-snapshot-3")
def test_snapshot_refuses_a_url_without_a_database(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgres://u:leak-canary@db:5432/")
    monkeypatch.setenv("TAP_SNAPSHOT_DIR", str(tmp_path))
    with pytest.raises(preboot.PrebootError, match=r"^snapshot: DATABASE_URL has no database name") as caught:
        preboot._take_snapshot()
    assert "leak-canary" not in str(caught.value)


@pytest.mark.spec("req-boot-snapshot-3")
def test_snapshot_reports_a_failed_dump(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    parts = urlsplit(_test_database_url())
    monkeypatch.setenv("DATABASE_URL", urlunsplit(parts._replace(path="/tap_no_such_database")))
    monkeypatch.setenv("TAP_SNAPSHOT_DIR", str(tmp_path))
    with pytest.raises(preboot.PrebootError, match=r"^snapshot: pg_dump failed \(exit 1\): .*tap_no_such_database"):
        preboot._take_snapshot()


@pytest.mark.spec("req-tap-backup-database-1")
def test_one_pg_dump_invocation_site() -> None:
    """Every ``pg_dump`` run in ``tap/`` goes through ``tap/pgdump.py``."""
    sites = []
    for path in sorted((REPO_ROOT / "tap").rglob("*.py")):
        rel = path.relative_to(REPO_ROOT).as_posix()
        if "/tests/" in rel or rel == "tap/pgdump.py":
            continue
        text = path.read_text(encoding="utf-8")
        if re.search(r"""(which\(|\[)\s*["']pg_dump["']""", text):
            sites.append(rel)
    assert sites == []


@pytest.mark.parametrize(
    ("url", "dsn"),
    [
        (
            "postgres://tap:leak-canary@db:5432/tap?sslmode=verify-full",
            "postgres://tap@db:5432/tap?sslmode=verify-full",
        ),
        ("postgres://tap@db/tap", "postgres://tap@db:5432/tap"),
        ("postgres://u@db:5432/tap?host=/var/run/postgresql", "postgres://u@db:5432/tap?host=/var/run/postgresql"),
        # The snapshot's defaults, kept: a URL naming no host, user or port meant localhost, postgres, 5432.
        ("postgresql:///tap", "postgresql://postgres@localhost:5432/tap"),
        # A password given as a query option overrides the userinfo one in libpq, and never reaches argv.
        (
            "postgres://tap:other@db:5432/tap?password=leak-canary&sslmode=require",
            "postgres://tap@db:5432/tap?sslmode=require",
        ),
    ],
)
def test_connection_keeps_options_and_moves_the_password(url: str, dsn: str) -> None:
    from tap.pgdump import connection

    conn = connection(url)
    assert conn.flags == ("--dbname", dsn)
    assert all("leak-canary" not in flag for flag in conn.flags)
    assert conn.env == ({"PGPASSWORD": "leak-canary"} if "leak-canary" in url else {})
