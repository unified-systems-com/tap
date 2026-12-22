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


def _flags(host: str = "db", port: str = "5432", user: str = "tap", db: str = "tap") -> tuple[str, ...]:
    return ("--host", host, "--port", port, "--username", user, "--dbname", db)


@pytest.mark.parametrize(
    ("url", "flags", "env"),
    [
        # The snapshot's flags, unchanged: the password only in PGPASSWORD.
        ("postgres://tap:leak-canary@db:5432/tap", _flags(), {"PGPASSWORD": "leak-canary"}),
        # The snapshot's defaults, kept: no host, user or port meant localhost, postgres, 5432.
        ("postgresql:///tap", _flags(host="localhost", user="postgres"), {}),
        # Query options travel in libpq's environment, never on argv; a query password wins, as in libpq.
        (
            "postgres://tap:other@db:5432/tap?password=leak-canary&sslmode=verify-full&sslrootcert=/ca.pem",
            _flags(),
            {"PGPASSWORD": "leak-canary", "PGSSLMODE": "verify-full", "PGSSLROOTCERT": "/ca.pem"},
        ),
        # A literal "+" stays a "+", as libpq decodes a URI; "%2B" decodes to "+" too.
        ("postgres://tap@db/tap?password=a+b%2Bc", _flags(), {"PGPASSWORD": "a+b+c"}),
        # A query option naming the endpoint wins over the URL's own, as in libpq.
        (
            "postgresql:///tap?user=svc&host=/var/run/postgresql",
            _flags(host="/var/run/postgresql", user="svc"),
            {},
        ),
    ],
)
def test_connection_puts_only_the_endpoint_on_argv(url: str, flags: tuple[str, ...], env: dict[str, str]) -> None:
    from tap.pgdump import connection

    conn = connection(url)
    assert conn.flags == flags
    assert conn.env == env


def test_an_option_pg_dump_takes_only_on_argv_is_refused_without_its_value() -> None:
    from tap.pgdump import DumpError, connection

    with pytest.raises(DumpError, match="'sslpassword'") as caught:
        connection("postgres://tap@db/tap?sslpassword=leak-canary")
    assert "leak-canary" not in str(caught.value)


@pytest.mark.spec("req-boot-snapshot-3")
def test_snapshot_drops_and_names_an_option_pg_dump_takes_only_on_argv(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Q312a: the snapshot always dumped without the URL's options, so such an option never stops a boot."""
    monkeypatch.setenv("DATABASE_URL", _test_database_url() + "?keepalives_idle=30&sslpassword=leak-canary")
    monkeypatch.setenv("TAP_SNAPSHOT_DIR", str(tmp_path))
    with caplog.at_level("WARNING", logger=preboot.logger.name):
        path = preboot._take_snapshot()
    assert path.read_bytes()[:5] == b"PGDMP"
    warned = [r.getMessage() for r in caplog.records if "[3b1e]" in r.getMessage()]
    assert len(warned) == 2
    assert any("'keepalives_idle'" in m for m in warned)
    assert any("'sslpassword'" in m for m in warned)
    assert all("leak-canary" not in r.getMessage() for r in caplog.records)
