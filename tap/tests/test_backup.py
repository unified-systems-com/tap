"""The full backup, phase 1: ``create --only db`` and ``verify`` (specs/spec-tap-backup.md).

One archive is taken per module from the test run's own database and read by many tests; the
tests that need a failure, a refusal or a crafted archive build their own.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import tarfile
import time
import uuid
from collections.abc import Iterator
from compression import zstd
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import pytest
from django.db import connection

from tap import backup, env_registry, installation_identity
from tap.credential_patterns import scan_text
from tap.guards.base import REPO_ROOT

GRID_ID = str(uuid.uuid7())


def _test_database_url() -> str:
    """``DATABASE_URL`` pointed at the test run's own database, never the dev database."""
    parts = urlsplit(os.environ["DATABASE_URL"])
    return urlunsplit(parts._replace(path="/" + connection.settings_dict["NAME"]))


def _environ(**extra: str) -> dict[str, str]:
    environ = {
        "DATABASE_URL": _test_database_url(),
        "TAP_BOOT_PROFILE": "core_dev",
        "TAP_GRID_ID": GRID_ID,
        "SECRET_KEY": "test-only-key-not-a-secret",
        "TAP_BASE_URL": "https://tap.example.test",
        "TAP_FILES_ROOT": "/srv/tap/files",
        "PATH": os.environ.get("PATH", ""),
    }
    environ.update(extra)
    return environ


#: ``--only files`` as this build takes it: the components later phase-2 PRs deliver are skipped.
ONLY_FILES = ["--only", "files", "--skip", "file-store", "--skip", "plugin-data", "--skip", "local-plugins"]

DECLARED = ["--reason", "phase 1 test", "--mode", "live", "--secret-key", "exclude", "--secrets", "exclude",
            "--no-password"]  # fmt: skip


def _create(tmp_path: Path, *extra: str, environ: dict[str, str] | None = None, **kw: Any) -> Path:
    args = backup.build_parser().parse_args(["create", *DECLARED, "--only", "db", "--output", str(tmp_path), *extra])
    environ = environ or _environ()
    return backup.create(backup.plan_create(args, environ), environ, ["test"], print_=lambda _l: None, **kw)


def _left(directory: Path) -> list[str]:
    """What a ``create`` left in its output directory, besides the lock file every run holds."""
    return sorted(p.name for p in directory.iterdir() if p.name != backup.LOCK_FILE)


def _members(archive: Path) -> dict[str, bytes]:
    with archive.open("rb") as raw, zstd.ZstdFile(raw) as stream, tarfile.open(fileobj=stream, mode="r|") as tar:
        out = {}
        for info in tar:
            body = tar.extractfile(info)
            out[info.name] = body.read() if body else b""
        return out


def _repack(path: Path, members: list[tuple[tarfile.TarInfo, bytes]]) -> Path:
    with path.open("wb") as raw, zstd.ZstdFile(raw, "w") as stream, tarfile.open(fileobj=stream, mode="w") as tar:
        for info, body in members:
            tar.addfile(info, io.BytesIO(body) if info.isreg() else None)
    return path


def _file(name: str, body: bytes) -> tuple[tarfile.TarInfo, bytes]:
    info = tarfile.TarInfo(name)
    info.size = len(body)
    return info, body


def _rewritten(archive: Path, target: Path, changes: dict[str, bytes], *, resum: bool = False) -> Path:
    members = _members(archive)
    members.update(changes)
    if resum:
        members[backup.SUMS] = "".join(
            f"{hashlib.sha256(body).hexdigest()}  {name}\n"
            for name, body in sorted(members.items())
            if name != backup.SUMS
        ).encode()
    return _repack(target, [_file(name, body) for name, body in members.items()])


@pytest.fixture(scope="module")
def taken(
    django_db_setup: None, django_db_blocker: Any, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[tuple[Path, list[str]]]:
    """One archive of the test database, and what ``create`` printed."""
    out = tmp_path_factory.mktemp("taken")
    printed: list[str] = []
    with django_db_blocker.unblock():
        args = backup.build_parser().parse_args(["create", *DECLARED, "--only", "db", "--output", str(out)])
        environ = _environ()
        archive = backup.create(backup.plan_create(args, environ), environ, ["test"], print_=printed.append)
    yield archive, printed


@pytest.fixture
def manifest(taken: tuple[Path, list[str]]) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(_members(taken[0])[backup.MANIFEST])
    return loaded


# --- declarations and phases ------------------------------------------------------------------------


def _refusal(argv: list[str], environ: dict[str, str] | None = None) -> str:
    args = backup.build_parser().parse_args(argv)
    with pytest.raises(backup.Refused) as caught:
        backup.plan_create(args, environ or {})
    return str(caught.value)


@pytest.mark.spec("req-tap-backup-declarations-1")
@pytest.mark.spec("req-tap-backup-consistency-3")
@pytest.mark.spec("req-tap-backup-manifest-2")
def test_every_missing_declaration_is_named_at_once(capsys: pytest.CaptureFixture[str]) -> None:
    status = backup.main(["create", "--only", "db"], {"DATABASE_URL": "postgresql://u:p@unreachable.invalid/x"})
    err = capsys.readouterr().err
    assert status == backup.EXIT_REFUSED
    for needed in ("--reason", "--mode", "--secret-key", "--secrets", "--no-password"):
        assert needed in err
    assert "connect" not in err


@pytest.mark.spec("req-tap-backup-manifest-2")
def test_a_blank_reason_is_missing() -> None:
    argv = ["create", "--reason", "  ", *DECLARED[2:], "--only", "db"]
    assert "--reason" in _refusal(argv)


@pytest.mark.spec("req-tap-backup-declarations-2")
@pytest.mark.parametrize("flag", ["--secrets", "--secret-key"])
def test_secrets_without_a_password_are_refused(flag: str) -> None:
    argv = ["create", "--reason", "r", "--mode", "live", "--secret-key", "exclude", "--secrets", "exclude",
            flag, "include", "--no-password", "--only", "db"]  # fmt: skip
    assert "unencrypted archive" in _refusal(argv)


@pytest.mark.spec("req-tap-backup-forensic-default-4")
@pytest.mark.parametrize("name", sorted(backup.UNSKIPPABLE))
def test_the_core_cannot_be_skipped(name: str) -> None:
    message = _refusal(["create", *DECLARED, "--only", "db", "--skip", name])
    assert f"--skip {name} is refused: " in message
    assert backup.UNSKIPPABLE[name] in message


@pytest.mark.parametrize(
    ("extra", "environ", "phase"),
    [
        ([], {}, 2),
        (["--only", "files"], {}, 2),
        (["--only", "files", "--skip", "file-store", "--skip", "plugin-data"], {}, 2),
        (["--only", "db", "--vendor-all"], {}, 2),
    ],
)
def test_later_phase_options_are_refused_naming_the_phase(
    extra: list[str], environ: dict[str, str], phase: int
) -> None:
    assert f"arrives in phase {phase} of the Build Order" in _refusal(["create", *DECLARED, *extra], environ)


@pytest.mark.parametrize(
    ("extra", "said"),
    [
        (["--only", "db", "--skip", "logs"], "the files phase is not taken"),
        (["--only", "db", "--skip", "db"], "leaves no phase to take"),
        ([*ONLY_FILES, "--skip", "db"], "the database is not taken"),
        ([*ONLY_FILES, "--exclude-history"], "need the database"),
    ],
)
def test_a_skip_with_nothing_to_skip_is_refused(extra: list[str], said: str) -> None:
    assert said in _refusal(["create", *DECLARED, *extra])


@pytest.mark.parametrize(
    ("password", "environ"),
    [(["--password-prompt"], {}), (["--password-file", "/nonexistent"], {}), ([], {"TAP_BACKUP_PASSWORD": "x"})],
)
def test_a_password_is_refused_naming_phase_4(password: list[str], environ: dict[str, str]) -> None:
    argv = ["create", *DECLARED[:8], *password, "--only", "db"]
    assert "arrives in phase 4 of the Build Order" in _refusal(argv, environ)


@pytest.mark.parametrize(
    ("argv", "phase"),
    [(["verify", "x.tar.zst", "--restore"], "phase 3"), (["restore-prepare"], "phase 3"), (["inspect"], "no phase")],
)
def test_later_commands_are_refused_naming_the_phase(
    argv: list[str], phase: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert backup.main(argv, {}) == backup.EXIT_REFUSED
    assert phase in capsys.readouterr().err


@pytest.mark.spec("req-tap-backup-consistency-3")
def test_maintenance_runs_only_under_the_wrapper() -> None:
    args = backup.build_parser().parse_args(["create", *DECLARED[:2], "--mode", "maintenance", *DECLARED[4:],
                                             "--only", "db"])  # fmt: skip
    plan = backup.plan_create(args, {})
    with pytest.raises(backup.Refused, match="scripts/tap-backup"):
        backup.check_maintenance(plan, {})
    assert backup.check_maintenance(plan, {"TAP_BACKUP_SERVICES_STOPPED_AT": "2026-12-22T00:00:00Z"})


# --- the components -------------------------------------------------------------------------------


@pytest.mark.spec("req-tap-backup-forensic-default-3")
def test_the_component_registry_has_no_default_off_state() -> None:
    assert set(backup.COMPONENTS.values()) <= {backup.DB_PHASE, backup.FILES_PHASE, backup.CORE}
    args = backup.build_parser().parse_args(["create", *DECLARED, "--only", "db"])
    plan = backup.plan_create(args, {})
    every = {name: [f"x/{name}"] for name in backup.COMPONENTS}
    states = backup.contents(plan, every)
    # Captured, every component is included: nothing is off unless a request or a named state says so.
    assert {n for n, e in states.items() if e["state"] != "included"} == set()
    fixed = {"db-roles", "app-logs", "dev-credentials", "secret-key", "secret-values"}
    uncaptured = backup.contents(plan, {n: m for n, m in every.items() if n not in fixed})
    assert {n for n, e in uncaptured.items() if e["state"] != "included"} == fixed


@pytest.mark.spec("req-tap-backup-forensic-default-5")
@pytest.mark.spec("req-tap-backup-manifest-3")
@pytest.mark.spec("req-tap-backup-forensic-default-1")
def test_only_db_holds_the_database_and_the_core(taken: tuple[Path, list[str]], manifest: dict[str, Any]) -> None:
    names = set(_members(taken[0]))
    assert {backup.MANIFEST, backup.SUMS, backup.DUMP, backup.TOC, backup.PROFILE, backup.ENV_FILE} <= names
    contents = manifest["contents"]
    assert set(contents) == set(backup.COMPONENTS)
    for name, phase in backup.COMPONENTS.items():
        if phase == backup.FILES_PHASE:
            assert contents[name]["state"] == "omitted" and contents[name]["by"] == "request", name
    assert contents["db"] == {"state": "included", "members": [backup.DUMP, backup.TOC]}
    assert contents["db-roles"]["state"] == "not-captured"
    assert contents["app-logs"]["state"] == "not-captured"
    assert contents["dev-credentials"] == {"state": "omitted", "by": "default", "note": backup.DEV_CREDENTIALS_NOTE}
    assert contents["secret-key"]["by"] == contents["secret-values"]["by"] == "request"


# --- the manifest ---------------------------------------------------------------------------------


@pytest.mark.spec("req-tap-backup-manifest-1")
@pytest.mark.spec("req-tap-backup-declarations-3")
def test_the_manifest_is_valid_and_records_every_declaration(manifest: dict[str, Any]) -> None:
    backup.validate_manifest(manifest)
    declared = manifest["acquisition"]["declarations"]
    assert declared["secret_key"] == declared["secrets"] == "exclude"
    assert declared["password_given"] is False
    assert declared["only"] == "db"
    assert manifest["acquisition"]["reason"] == "phase 1 test"
    assert manifest["acquisition"]["mode"] == "live"
    assert manifest["instance"]["grid_id"] == GRID_ID


@pytest.mark.spec("req-tap-backup-consistency-1")
def test_the_snapshot_time_falls_inside_the_capture(manifest: dict[str, Any]) -> None:
    acquisition = manifest["acquisition"]
    assert acquisition["started_at"] <= acquisition["db_snapshot_at"] <= acquisition["finished_at"]


@pytest.mark.django_db
@pytest.mark.spec("req-tap-backup-manifest-4")
def test_the_migration_heads_are_the_dumped_databases(manifest: dict[str, Any]) -> None:
    with connection.cursor() as cur:
        cur.execute("SELECT DISTINCT ON (app) app, name FROM django_migrations ORDER BY app, applied DESC, id DESC")
        assert manifest["instance"]["migrations"] == dict(cur.fetchall())


@pytest.mark.django_db
@pytest.mark.spec("req-tap-backup-manifest-5")
def test_the_keystones_are_described_oldest_first(manifest: dict[str, Any]) -> None:
    with connection.cursor() as cur:
        cur.execute("SELECT name, description FROM grid_keystone ORDER BY id")
        expected = [{"name": n, "description": d} for n, d in cur.fetchall()]
    assert manifest["instance"]["keystones"] == expected


# --- the database ---------------------------------------------------------------------------------


@pytest.mark.spec("req-tap-backup-database-2")
def test_every_table_has_its_data_in_the_dump(taken: tuple[Path, list[str]], manifest: dict[str, Any]) -> None:
    toc = _members(taken[0])[backup.TOC].decode()
    for qualified in manifest["instance"]["tables"]:
        schema, table = qualified.split(".", 1)
        assert f"TABLE DATA {schema} {table} " in toc, qualified


@pytest.mark.spec("req-tap-backup-database-3")
@pytest.mark.spec("req-tap-backup-forensic-default-2")
def test_excluded_history_keeps_its_schema_and_source_counts(django_db_blocker: Any, tmp_path: Path) -> None:
    with django_db_blocker.unblock():
        archive = _create(tmp_path, "--exclude-history", "--exclude-transient")
    members = _members(archive)
    manifest = json.loads(members[backup.MANIFEST])
    toc = members[backup.TOC].decode()
    excluded = [name for name, entry in manifest["instance"]["tables"].items() if entry.get("data_excluded")]
    assert any("historical" in name for name in excluded)
    assert "public.django_session" in excluded
    for qualified in excluded:
        schema, table = qualified.split(".", 1)
        assert f"TABLE {schema} {table} " in toc
        assert f"TABLE DATA {schema} {table} " not in toc
        assert manifest["instance"]["tables"][qualified]["rows"] >= 0
    assert manifest["contents"]["db-history-data"]["by"] == "request"
    assert manifest["contents"]["db-transient-data"]["by"] == "request"


@pytest.mark.spec("req-tap-backup-database-4")
def test_an_older_pg_dump_is_refused_before_any_member(
    django_db_blocker: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backup, "pg_dump_version", lambda: ("pg_dump (PostgreSQL) 9.6", 9))
    with (
        django_db_blocker.unblock(),
        pytest.raises(backup.BackupError, match=r"pg_dump 9 is older than .*Postgres \d+"),
    ):
        _create(tmp_path)
    assert _left(tmp_path) == []


# --- the command ----------------------------------------------------------------------------------


@pytest.mark.spec("req-tap-backup-command-1")
def test_the_tool_runs_where_django_setup_would_fail(django_db_blocker: Any, tmp_path: Path) -> None:
    environ = {**_environ(), "DJANGO_SETTINGS_MODULE": "tap_no_such_settings", "PYTHONPATH": str(REPO_ROOT)}
    with django_db_blocker.unblock():
        environ["DATABASE_URL"] = _test_database_url()
        done = subprocess.run(  # nosec B603  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit — fixed argv: this interpreter and the tool
            [sys.executable, "-m", "tap.backup", "create", *DECLARED, "--only", "db", "--output", str(tmp_path)],
            capture_output=True, text=True, env=environ, cwd=REPO_ROOT, check=False,
        )  # fmt: skip
    assert done.returncode == 0, done.stderr
    probe = "import sys, tap.backup; print('django.conf' in sys.modules)"
    imported = subprocess.run(  # nosec B603  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit — fixed argv: this interpreter and a fixed probe
        [sys.executable, "-c", probe], capture_output=True, text=True, cwd=REPO_ROOT, check=True
    )
    assert imported.stdout.strip() == "False"


@pytest.mark.spec("req-tap-backup-command-2")
def test_manage_py_backup_hands_its_arguments_over(monkeypatch: pytest.MonkeyPatch) -> None:
    from django.core.management import ManagementUtility

    seen: list[list[str]] = []

    def main(argv: list[str]) -> int:
        seen.append(list(argv))
        return 7

    monkeypatch.setattr(backup, "main", main)
    with pytest.raises(SystemExit) as caught:
        ManagementUtility(["manage.py", "backup", "verify", "a.tar.zst", "--expected-digest", "ab"]).execute()
    assert caught.value.code == 7
    assert seen == [["verify", "a.tar.zst", "--expected-digest", "ab"]]


@pytest.mark.spec("req-tap-backup-command-3")
def test_the_output_is_private(taken: tuple[Path, list[str]]) -> None:
    archive = taken[0]
    assert archive.stat().st_mode & 0o777 == 0o600
    assert Path(str(archive) + ".digest").stat().st_mode & 0o777 == 0o600
    assert archive.parent.stat().st_mode & 0o777 == 0o700


@pytest.mark.spec("req-tap-backup-command-4")
def test_backup_directories_are_ignored_by_git() -> None:
    lines = (REPO_ROOT / ".gitignore").read_text().splitlines()
    assert ".tap-backups/" in lines and ".tap-restore-staging/" in lines


@pytest.mark.spec("req-tap-backup-command-5")
def test_the_owner_password_comes_from_the_installation_volume(django_db_blocker: Any, tmp_path: Path) -> None:
    """An installation whose owning role was re-keyed: the deploy config's password is dead."""
    import psycopg
    from psycopg import sql

    role = f"tap_backup_n1_{secrets.token_hex(4)}"
    live = secrets.token_urlsafe(24)
    with django_db_blocker.unblock():
        admin_url = _test_database_url()
        parts = urlsplit(admin_url)
        with psycopg.connect(admin_url, autocommit=True) as admin:
            admin.execute(  # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query — psycopg.sql quotes the name and the literal
                sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} IN ROLE pg_read_all_data").format(
                    sql.Identifier(role), sql.Literal(live)
                )
            )
        try:
            volume = tmp_path / "installation"
            volume.mkdir()
            (volume / installation_identity.IDENTITY_FILE).write_text(json.dumps({
                "schema": installation_identity.STATE_SCHEMA, "status": "active", "grid_id": GRID_ID,
                "secret_key": "minted-test-key", "owner_password": live, "search_password": "unused",
            }))  # fmt: skip
            dead = urlunsplit(parts._replace(netloc=f"{role}:bootstrap-dead@{parts.hostname}:{parts.port or 5432}"))
            environ = _environ(DATABASE_URL=dead, TAP_BOOT_PROFILE="operator_sso", TAP_INSTALLATION_DIR=str(volume))
            printed: list[str] = []
            args = backup.build_parser().parse_args(
                ["create", *DECLARED, "--only", "db", "--output", str(tmp_path / "out")]
            )
            archive = backup.create(backup.plan_create(args, environ), environ, ["test"], print_=printed.append)
        finally:
            with psycopg.connect(admin_url, autocommit=True) as admin:
                drop = sql.SQL("DROP ROLE {}").format(sql.Identifier(role))
                admin.execute(drop)  # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query — psycopg.sql.Identifier quotes the name  # fmt: skip
    members = _members(archive)
    assert all(live.encode() not in body for body in members.values())
    assert all(live not in line for line in printed)
    env = members[backup.ENV_FILE].decode()
    assert f"DATABASE_URL='postgresql://{role}@" in env or f"DATABASE_URL='postgres://{role}@" in env


# --- output ---------------------------------------------------------------------------------------


@pytest.mark.spec("req-tap-backup-output-1")
def test_nothing_is_written_outside_the_output_directory(
    django_db_blocker: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scratch = tmp_path / "tmpdir"
    scratch.mkdir()
    monkeypatch.setenv("TMPDIR", str(scratch))
    with django_db_blocker.unblock():
        _create(tmp_path / "out")
    assert list(scratch.iterdir()) == []


@pytest.mark.spec("req-tap-backup-output-2")
@pytest.mark.parametrize("step", ["dump", "pack", "sidecar-write", "sidecar-rename", "archive-rename"])
def test_a_failed_create_leaves_nothing(django_db_blocker: Any, tmp_path: Path, step: str) -> None:
    with django_db_blocker.unblock(), pytest.raises(backup.BackupError, match=f"injected failure at {step}"):
        _create(tmp_path, fail_at=step)
    assert _left(tmp_path) == []


@pytest.mark.spec("req-tap-backup-output-4")
@pytest.mark.spec("req-tap-backup-output-6")
@pytest.mark.parametrize("step", ["sidecar-write", "sidecar-rename", "archive-rename"])
def test_replace_keeps_the_previous_pair_on_failure(
    django_db_blocker: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    monkeypatch.setattr(backup, "_stamp", lambda: "20261222T000000Z")
    with django_db_blocker.unblock():
        first = _create(tmp_path)
        before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
        with pytest.raises(backup.Refused, match="--replace"):
            _create(tmp_path)
        with pytest.raises(backup.BackupError, match=f"injected failure at {step}"):
            _create(tmp_path, "--replace", fail_at=step)
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
    assert first.exists()


@pytest.mark.spec("req-tap-backup-output-4")
def test_replace_publishes_the_new_pair(
    django_db_blocker: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backup, "_stamp", lambda: "20261222T000000Z")
    with django_db_blocker.unblock():
        _create(tmp_path)
        archive = _create(tmp_path, "--replace")
    assert _left(tmp_path) == sorted([archive.name, archive.name + ".digest"])


def test_a_killed_creates_leftovers_are_cleared_only_with_the_marker(tmp_path: Path) -> None:
    name = f"tap-backup-{GRID_ID}-20261222T000000Z"
    marked = tmp_path / f"{name}.staging"
    marked.mkdir()
    (marked / backup.STAGING_MARKER).write_text(name)
    (tmp_path / f"{name}.tar.zst.partial").write_bytes(b"x")
    other = f"tap-backup-{GRID_ID}-20261222T000001Z"
    (tmp_path / f"{other}.staging").mkdir()
    (tmp_path / f"{other}.tar.zst.partial").write_bytes(b"x")
    done = backup.prepare_output(tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == [f"{other}.staging", f"{other}.tar.zst.partial"]
    assert any("removed the leftover" in line for line in done)


# --- hashes and the digest ------------------------------------------------------------------------


@pytest.mark.spec("req-tap-backup-integrity-1")
def test_sha256sum_checks_the_extracted_archive(taken: tuple[Path, list[str]], tmp_path: Path) -> None:
    for name, body in _members(taken[0]).items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(body)
    listed = {line.split("  ", 1)[1] for line in (tmp_path / backup.SUMS).read_text().splitlines()}
    assert listed == set(_members(taken[0])) - {backup.SUMS}
    subprocess.run(["sha256sum", "-c", backup.SUMS], cwd=tmp_path, check=True, capture_output=True)  # nosec B603 B607  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit — fixed argv


@pytest.mark.spec("req-tap-backup-integrity-5")
def test_the_digest_is_printed_and_kept_beside_the_archive(taken: tuple[Path, list[str]]) -> None:
    archive, printed = taken
    expected = hashlib.sha256(_members(archive)[backup.SUMS]).hexdigest()
    assert printed[-1] == expected
    sidecar = json.loads(Path(str(archive) + ".digest").read_text())
    assert sidecar == {"schema": backup.DIGEST_SCHEMA_ID, "archive_digest": expected}


@pytest.mark.spec("req-tap-backup-verify-1")
def test_verify_passes_a_fresh_archive(taken: tuple[Path, list[str]]) -> None:
    report = backup.verify(taken[0], expected_digest=taken[1][-1])
    assert report.anchored and report.database_included


@pytest.mark.spec("req-tap-backup-integrity-2")
@pytest.mark.spec("req-tap-backup-verify-1")
@pytest.mark.parametrize("member", [backup.ENV_FILE, backup.PROFILE, backup.MANIFEST])
def test_one_changed_byte_is_named(taken: tuple[Path, list[str]], tmp_path: Path, member: str) -> None:
    body = bytearray(_members(taken[0])[member])
    body[-2] ^= 0x01
    damaged = _rewritten(taken[0], tmp_path / "damaged.tar.zst", {member: bytes(body)})
    with pytest.raises(backup.BackupError, match=f"member '{member}' does not match its hash"):
        backup.verify(damaged, expected_digest=None)


@pytest.mark.spec("req-tap-backup-integrity-3")
def test_an_added_member_is_caught(taken: tuple[Path, list[str]], tmp_path: Path) -> None:
    extra = _rewritten(taken[0], tmp_path / "extra.tar.zst", {"logs/added.log": b"x"})
    with pytest.raises(backup.BackupError, match="'logs/added.log' is in the archive but not listed"):
        backup.verify(extra, expected_digest=None)


@pytest.mark.spec("req-tap-backup-integrity-4")
def test_the_anchor_catches_a_consistent_rewrite(taken: tuple[Path, list[str]], tmp_path: Path) -> None:
    forged = _rewritten(taken[0], tmp_path / "forged.tar.zst", {backup.ENV_FILE: b"TAP_BASE_URL='x'\n"}, resum=True)
    assert backup.verify(forged, expected_digest=None).anchored is False
    with pytest.raises(backup.BackupError, match="does not match the expected digest"):
        backup.verify(forged, expected_digest=taken[1][-1])


# --- the checked reader ---------------------------------------------------------------------------


def _link(name: str, kind: bytes) -> tuple[tarfile.TarInfo, bytes]:
    info = tarfile.TarInfo(name)
    info.type = kind
    info.linkname = "/etc/passwd"
    return info, b""


@pytest.mark.parametrize(
    ("members", "match"),
    [
        pytest.param([_file("../x", b"x")], "escapes the archive", marks=pytest.mark.spec("req-tap-backup-safe-read-1")),
        pytest.param([_file("/x", b"x")], "absolute path", marks=pytest.mark.spec("req-tap-backup-safe-read-1")),
        pytest.param([_file("logs/../../x", b"x")], "escapes", marks=pytest.mark.spec("req-tap-backup-safe-read-1")),
        pytest.param([_link("logs/l", tarfile.SYMTYPE)], "symbolic link", marks=pytest.mark.spec("req-tap-backup-safe-read-2")),
        pytest.param([_link("logs/h", tarfile.LNKTYPE)], "hard link", marks=pytest.mark.spec("req-tap-backup-safe-read-2")),
        pytest.param([_file("logs/a", b"1"), _file("logs/a", b"2")], "appears twice", marks=pytest.mark.spec("req-tap-backup-safe-read-3")),
        pytest.param([_file("stray.txt", b"x")], "outside the archive layout", marks=pytest.mark.spec("req-tap-backup-safe-read-4")),
    ],
)  # fmt: skip
def test_the_reader_refuses_before_writing(
    tmp_path: Path, members: list[tuple[tarfile.TarInfo, bytes]], match: str
) -> None:
    archive = _repack(tmp_path / "bad.tar.zst", members)
    staging = tmp_path / "staging"
    staging.mkdir()
    with pytest.raises(backup.BackupError, match=match):
        backup.extract_checked(archive, staging)
    assert list(staging.iterdir()) == []
    assert not (tmp_path.parent / "x").exists()


# --- boot profile and environment ----------------------------------------------------------------


@pytest.mark.spec("req-tap-backup-boot-1")
def test_the_active_profile_is_byte_identical(taken: tuple[Path, list[str]]) -> None:
    assert _members(taken[0])[backup.PROFILE] == (REPO_ROOT / "boot" / "core_dev.boot.json").read_bytes()


@pytest.mark.spec("req-tap-backup-env-1")
@pytest.mark.spec("req-tap-backup-env-7")
@pytest.mark.spec("req-tap-backup-env-4")
def test_the_environment_member(taken: tuple[Path, list[str]]) -> None:
    env = _members(taken[0])[backup.ENV_FILE].decode()
    setting, wiring = env.split("# wiring:", 1)
    assert "TAP_BASE_URL='https://tap.example.test'" in setting
    assert "TAP_FILES_ROOT='/srv/tap/files'" in wiring
    url_line = next(line for line in wiring.splitlines() if line.startswith("DATABASE_URL="))
    assert url_line == f"DATABASE_URL='{backup.without_password(_test_database_url())}'"
    assert urlsplit(url_line.split("=", 1)[1].strip("'")).password is None
    for line in env.splitlines():
        if "=" in line and not line.startswith("#"):
            assert env_registry.classify(line.split("=", 1)[0]) in env_registry.CAPTURED_BY_VALUE
    assert "SECRET_KEY" not in env and "PATH=" not in env
    assert scan_text(env) == []


@pytest.mark.spec("req-tap-backup-env-2")
def test_an_unregistered_variable_is_refused_before_any_member(django_db_blocker: Any, tmp_path: Path) -> None:
    with django_db_blocker.unblock(), pytest.raises(backup.Refused, match="TAP_NOT_A_REAL_SETTING"):
        _create(tmp_path, environ=_environ(TAP_NOT_A_REAL_SETTING="1"))
    assert _left(tmp_path) == []


@pytest.mark.spec("req-tap-backup-env-6")
def test_the_backups_own_inputs_are_neither_refused_nor_captured() -> None:
    environ = _environ(TAP_BACKUP_PASSWORD="opens-the-archive", TAP_BACKUP_DIR="/backups")
    backup.check_environment(environ)
    env = backup.environment_member(environ)
    assert "TAP_BACKUP" not in env and "opens-the-archive" not in env


def test_dotenv_values_read_back_unchanged() -> None:
    assert backup._dotenv_value("plain") == "'plain'"
    assert backup._dotenv_value("it's $HOME") == '"it\'s $$HOME"'
    assert (
        backup.without_password("postgresql://u:p%40ss@h:5432/d?sslmode=require")
        == "postgresql://u@h:5432/d?sslmode=require"
    )


# --- round 1 of the review: recovery, the lock, the reader, verify's core, query passwords ---------


@pytest.mark.spec("req-tap-backup-output-4")
def test_a_replace_killed_between_the_renames_recovers_the_old_pair(tmp_path: Path) -> None:
    """Killed after the new sidecar was published but before the archive: the old pair comes back whole."""
    name = f"tap-backup-{GRID_ID}-20261222T000000Z"
    out = backup.Output(tmp_path, name)
    out.staging.mkdir()
    (out.staging / backup.STAGING_MARKER).write_text(f"{name}\n{backup.PHASE_SIDECAR}\n")
    out.previous(out.archive).write_bytes(b"old archive")
    out.previous(out.sidecar).write_bytes(b"old digest")
    out.sidecar.write_bytes(b"new digest")
    out.partial(out.archive).write_bytes(b"new archive, never published")
    backup.prepare_output(tmp_path)
    assert out.archive.read_bytes() == b"old archive"
    assert out.sidecar.read_bytes() == b"old digest"
    assert _left(tmp_path) == sorted([out.archive.name, out.sidecar.name])


@pytest.mark.spec("req-tap-backup-output-4")
def test_a_replace_killed_after_publishing_drops_the_old_pair(tmp_path: Path) -> None:
    name = f"tap-backup-{GRID_ID}-20261222T000000Z"
    out = backup.Output(tmp_path, name)
    out.staging.mkdir()
    (out.staging / backup.STAGING_MARKER).write_text(f"{name}\n{backup.PHASE_SIDECAR}\n")
    out.previous(out.archive).write_bytes(b"old archive")
    out.previous(out.sidecar).write_bytes(b"old digest")
    out.archive.write_bytes(b"new archive")
    out.sidecar.write_bytes(b"new digest")
    backup.prepare_output(tmp_path)
    assert (out.archive.read_bytes(), out.sidecar.read_bytes()) == (b"new archive", b"new digest")
    assert _left(tmp_path) == sorted([out.archive.name, out.sidecar.name])


@pytest.mark.spec("req-tap-backup-output-2")
def test_a_second_create_in_the_same_directory_is_refused(tmp_path: Path) -> None:
    """A running create's staging is never taken for a killed run's: the second run is refused at once."""
    name = f"tap-backup-{GRID_ID}-20261222T000000Z"
    out = backup.Output(tmp_path, name)
    with backup.output_lock(tmp_path):
        out.staging.mkdir()
        (out.staging / backup.STAGING_MARKER).write_text(name)
        with pytest.raises(backup.Refused, match=r"another create is running in .*\.tap-backup\.lock.*fuser"):
            with backup.output_lock(tmp_path):
                pass  # pragma: no cover — the lock is held
        assert out.staging.exists()
    with backup.output_lock(tmp_path):  # released: the next run gets it
        pass


@pytest.mark.spec("req-tap-backup-safe-read-1")
def test_an_archive_that_changes_between_the_passes_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clean = _repack(tmp_path / "clean.tar.zst", [_file("logs/a", b"1")])
    swapped = _repack(tmp_path / "swapped.tar.zst", [_file("logs/b", b"2")])
    real = backup.open_archive
    opened: list[Path] = []

    def open_twice(archive: Path) -> Any:
        opened.append(archive)
        return real(clean if len(opened) == 1 else swapped)

    monkeypatch.setattr(backup, "open_archive", open_twice)
    staging = tmp_path / "staging"
    staging.mkdir()
    with pytest.raises(backup.BackupError, match="changed while it was read"):
        backup.extract_checked(clean, staging)


@pytest.mark.spec("req-tap-backup-safe-read-1")
def test_the_second_pass_runs_every_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clean = _repack(tmp_path / "clean.tar.zst", [_file("logs/a", b"1")])
    hostile = _repack(tmp_path / "hostile.tar.zst", [_file("../escape", b"x")])
    real = backup.open_archive
    opened: list[Path] = []

    def open_twice(archive: Path) -> Any:
        opened.append(archive)
        return real(clean if len(opened) == 1 else hostile)

    monkeypatch.setattr(backup, "open_archive", open_twice)
    staging = tmp_path / "staging"
    staging.mkdir()
    with pytest.raises(backup.BackupError, match="escapes the archive"):
        backup.extract_checked(clean, staging)
    assert not (tmp_path / "escape").exists()


@pytest.mark.spec("req-tap-backup-verify-1")
@pytest.mark.parametrize("dropped", [backup.TOC, backup.DUMP, backup.PROFILE, backup.ENV_FILE])
def test_verify_requires_each_components_files(taken: tuple[Path, list[str]], tmp_path: Path, dropped: str) -> None:
    """A manifest that stops listing a required file, with SHA256SUMS rewritten to match, still fails."""
    members = _members(taken[0])
    manifest = json.loads(members[backup.MANIFEST])
    for entry in manifest["contents"].values():
        if entry["state"] == "included":
            entry["members"] = [m for m in entry["members"] if m != dropped] or entry["members"]
    members.pop(dropped)
    members[backup.MANIFEST] = (json.dumps(manifest) + "\n").encode()
    members[backup.SUMS] = "".join(
        f"{hashlib.sha256(body).hexdigest()}  {name}\n" for name, body in sorted(members.items()) if name != backup.SUMS
    ).encode()
    pared = _repack(tmp_path / "pared.tar.zst", [_file(n, b) for n, b in members.items()])
    with pytest.raises(backup.BackupError, match=f"lacks '{dropped}'|missing"):
        backup.verify(pared, expected_digest=None)


@pytest.mark.spec("req-tap-backup-forensic-default-4")
@pytest.mark.parametrize("component", ["boot-profile", "environment"])
def test_the_schema_requires_the_core(manifest: dict[str, Any], component: str) -> None:
    manifest["contents"][component] = {"state": "omitted", "by": "request"}
    with pytest.raises(backup.BackupError, match="does not match its schema"):
        backup.validate_manifest(manifest)


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("instance", "grid_id"), 4271),
        (("instance", "grid_id"), "schema-echo-canary"),
        (("acquisition", "reason"), ["schema-echo-canary"]),
        (("contents", "boot-profile"), "schema-echo-canary"),
    ],
)
def test_a_schema_error_never_echoes_the_value(manifest: dict[str, Any], path: tuple[str, str], value: Any) -> None:
    manifest[path[0]][path[1]] = value
    with pytest.raises(backup.BackupError, match="does not match its schema") as caught:
        backup.validate_manifest(manifest)
    message = str(caught.value)
    assert "schema-echo-canary" not in message
    assert "4271" not in message
    assert f"at {path[0]}/{path[1]}" in message


def test_a_missing_field_is_named_from_the_schema(manifest: dict[str, Any]) -> None:
    del manifest["acquisition"]["reason"]
    with pytest.raises(backup.BackupError, match=r"fails 'required' \(missing reason\)"):
        backup.validate_manifest(manifest)


@pytest.mark.spec("req-tap-backup-env-7")
def test_no_password_reaches_the_environment_member() -> None:
    url = "postgresql://svc:userinfo-canary@db:5432/tap?sslmode=require&password=query-canary&sslpassword=key-canary"
    env = backup.environment_member(_environ(DATABASE_URL=url))
    line = next(line for line in env.splitlines() if line.startswith("DATABASE_URL="))
    assert line == "DATABASE_URL='postgresql://svc@db:5432/tap?sslmode=require'"
    assert "canary" not in env
    # The other query options libpq reads are settings or paths, never a secret value.
    from tap import pgdump

    assert set(pgdump.LIBPQ_ENVIRONMENT) & backup.CREDENTIAL_OPTIONS == {"password"}


# --- scripts/tap-backup ---------------------------------------------------------------------------


def _wrapper(
    tmp_path: Path,
    *,
    services: str,
    run_output: str,
    run_status: int = 0,
    hold: Path | None = None,
    running_image: str = "sha256:web-image",
) -> tuple[Path, Path]:
    """A copy of scripts/tap-backup beside a fake scripts/dc and docker that log every call.

    Compose is configured with ``sha256:web-image``; the running web container runs ``running_image``.
    """
    root = tmp_path / "root"
    (root / "scripts").mkdir(parents=True)
    wrapper = root / "scripts" / "tap-backup"
    wrapper.write_text((REPO_ROOT / "scripts" / "tap-backup").read_text())
    wrapper.chmod(0o755)
    (root / "scripts" / "py").symlink_to(REPO_ROOT / "scripts" / "py")
    calls = tmp_path / "calls.log"
    services_cmd = "exit 1" if services == "FAIL" else f"printf '%s\\n' {services}"
    project = f"tapbackuptest-{secrets.token_hex(6)}"
    wait = f"while [ ! -e {hold} ]; do sleep 0.1; done; " if hold else ""
    fake = f"""#!/usr/bin/env bash
echo "$*" >> {calls}
case "$1 $2" in
  "ps --services") {services_cmd} ;;
  "ps -a") if [ "$4" = web ]; then echo cid-web; fi ;;
  "config --format") echo '{{"name": "{project}", "services": {{"db": {{"image": "tap-db:test"}}, "web": {{"image": "tap-web:test"}}}}}}' ;;
  "run "*) {wait}printf '%s\\n' {json.dumps(run_output)}; exit {run_status} ;;
esac
"""
    (root / "scripts" / "dc").write_text(fake)
    (root / "scripts" / "dc").chmod(0o755)
    (root / "bin").mkdir()
    (root / "bin" / "docker").write_text(f"""#!/usr/bin/env bash
echo "docker $*" >> {calls}
case "$1 $2" in
  "image inspect") [ "$5" = tap-web:test ] && echo sha256:web-image ;;
  "inspect --format") if [ "{running_image}" = FAIL ]; then exit 1; fi; [ "$4" = cid-web ] && echo {running_image} ;;
esac
""")
    (root / "bin" / "docker").chmod(0o755)
    return wrapper, calls


def _run_wrapper(wrapper: Path, out: Path) -> subprocess.CompletedProcess[str]:
    argv = [str(wrapper), "--output", str(out), "--", "--mode", "maintenance"]
    env = {**os.environ, "PATH": f"{wrapper.parent.parent / 'bin'}:{os.environ['PATH']}"}
    return subprocess.run(argv, capture_output=True, text=True, check=False, env=env)  # nosec B603  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit — the wrapper under test


@pytest.mark.spec("req-tap-backup-consistency-2")
def test_a_hostile_archive_line_never_chooses_a_host_path(tmp_path: Path) -> None:
    wrapper, calls = _wrapper(tmp_path, services="web db", run_output="archive: /tap-backups/../../escaped.tar.zst")
    done = _run_wrapper(wrapper, tmp_path / "out")
    assert done.returncode == 0, done.stderr
    assert "no archive name of the tool's form" in done.stderr
    assert not list(tmp_path.rglob("*.maintenance.json"))
    assert calls.read_text().splitlines()[-1] == "start web"


@pytest.mark.spec("req-tap-backup-consistency-2")
def test_a_failed_capture_writes_no_report_and_restarts(tmp_path: Path) -> None:
    line = f"archive: /tap-backups/tap-backup-{GRID_ID}-20261222T000000Z.tar.zst"
    wrapper, calls = _wrapper(tmp_path, services="web db", run_output=line, run_status=3)
    done = _run_wrapper(wrapper, tmp_path / "out")
    assert done.returncode == 3
    assert not list(tmp_path.rglob("*.maintenance.json"))
    assert "start web" in calls.read_text().splitlines()


@pytest.mark.spec("req-tap-backup-consistency-4")
def test_a_good_capture_writes_its_maintenance_report(tmp_path: Path) -> None:
    name = f"tap-backup-{GRID_ID}-20261222T000000Z.tar.zst"
    wrapper, calls = _wrapper(tmp_path, services="web db", run_output=f"archive: /tap-backups/{name}")
    done = _run_wrapper(wrapper, tmp_path / "out")
    assert done.returncode == 0, done.stderr
    report = json.loads((tmp_path / "out" / f"{name}.maintenance.json").read_text())
    assert report["services"] == ["web"] and report["restart"] == "ok"
    assert calls.read_text().splitlines().count("stop web") == 1


@pytest.mark.spec("req-tap-backup-consistency-2")
def test_a_failing_service_list_stops_nothing_and_takes_nothing(tmp_path: Path) -> None:
    wrapper, calls = _wrapper(tmp_path, services="FAIL", run_output="unused")
    done = _run_wrapper(wrapper, tmp_path / "out")
    assert done.returncode == 1
    assert "cannot list the running services" in done.stderr
    logged = calls.read_text()
    assert "stop" not in logged and "run " not in logged


@pytest.mark.spec("req-tap-backup-consistency-4")
def test_a_second_run_on_the_same_stack_is_refused_and_the_lock_is_released(tmp_path: Path) -> None:
    hold = tmp_path / "release"
    name = f"tap-backup-{GRID_ID}-20261222T000000Z.tar.zst"
    wrapper, calls = _wrapper(tmp_path, services="web db", run_output=f"archive: /tap-backups/{name}", hold=hold)
    argv = [str(wrapper), "--output", str(tmp_path / "one"), "--", "--mode", "maintenance"]
    env = {**os.environ, "PATH": f"{tmp_path / 'root' / 'bin'}:{os.environ['PATH']}"}
    first = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)  # nosec B603  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit — the wrapper under test
    try:
        while "run " not in (calls.read_text() if calls.exists() else ""):
            assert first.poll() is None, first.communicate()
            time.sleep(0.05)
        second = _run_wrapper(wrapper, tmp_path / "two")
        assert second.returncode == 1
        assert "another scripts/tap-backup is running on this stack" in second.stderr
        assert "/tmp/tap-backup-tapbackuptest-" in second.stderr and "fuser" in second.stderr
    finally:
        hold.touch()
        first.communicate(timeout=60)
    assert first.returncode == 0
    assert calls.read_text().splitlines().count("stop web") == 1
    again = _run_wrapper(wrapper, tmp_path / "three")  # released on exit
    assert again.returncode == 0, again.stderr


@pytest.mark.spec("req-tap-backup-consistency-2")
def test_the_lock_is_released_when_a_run_fails(tmp_path: Path) -> None:
    wrapper, _calls = _wrapper(tmp_path, services="web db", run_output="boom", run_status=3)
    assert _run_wrapper(wrapper, tmp_path / "one").returncode == 3
    assert _run_wrapper(wrapper, tmp_path / "two").returncode == 3  # not "another run holds the lock"


@pytest.mark.spec("req-tap-backup-output-4")
def test_a_replace_killed_between_the_two_moves_keeps_the_old_digest(tmp_path: Path) -> None:
    """Killed after the old archive moved aside but before its sidecar did: the old pair comes back whole."""
    name = f"tap-backup-{GRID_ID}-20261222T000000Z"
    out = backup.Output(tmp_path, name)
    out.staging.mkdir()
    (out.staging / backup.STAGING_MARKER).write_text(name)
    out.previous(out.archive).write_bytes(b"old archive")
    out.sidecar.write_bytes(b"old digest")
    out.partial(out.sidecar).write_bytes(b"new digest, never published")
    out.partial(out.archive).write_bytes(b"new archive, never published")
    backup.prepare_output(tmp_path)
    assert (out.archive.read_bytes(), out.sidecar.read_bytes()) == (b"old archive", b"old digest")
    assert _left(tmp_path) == sorted([out.archive.name, out.sidecar.name])


@pytest.mark.spec("req-tap-backup-env-7")
def test_an_encoded_password_key_is_stripped_as_libpq_reads_it() -> None:
    url = "postgresql://svc@db/tap?pass%77ord=lower-canary&ssl%70assword=key-canary&pass%57ord=kept&sslmode=require"
    stripped = backup.without_password(url)
    # libpq decodes keys and matches them case-sensitively: pass%77ord is password, pass%57ord is not a key.
    assert stripped == "postgresql://svc@db/tap?pass%57ord=kept&sslmode=require"
    assert "canary" not in backup.environment_member(_environ(DATABASE_URL=url))


@pytest.mark.spec("req-tap-backup-verify-1")
def test_verify_refuses_a_member_no_included_component_names(taken: tuple[Path, list[str]], tmp_path: Path) -> None:
    """The database marked omitted while its files are still in the archive: manifest and tar disagree."""
    members = _members(taken[0])
    manifest = json.loads(members[backup.MANIFEST])
    manifest["contents"]["db"] = {"state": "omitted", "by": "request", "note": "--only files"}
    for part in ("db-history-data", "db-transient-data"):
        manifest["contents"][part] = {"state": "omitted", "by": "request", "note": "--only files"}
    members[backup.MANIFEST] = (json.dumps(manifest) + "\n").encode()
    members[backup.SUMS] = "".join(
        f"{hashlib.sha256(body).hexdigest()}  {name}\n" for name, body in sorted(members.items()) if name != backup.SUMS
    ).encode()
    lying = _repack(tmp_path / "lying.tar.zst", [_file(n, b) for n, b in members.items()])
    with pytest.raises(backup.BackupError, match="component 'db' does not include it"):
        backup.verify(lying, expected_digest=None)


@pytest.mark.spec("req-tap-backup-verify-1")
def test_verify_refuses_a_stray_member(taken: tuple[Path, list[str]], tmp_path: Path) -> None:
    """A hashed file that no component lists: the tar holds more than the manifest describes."""
    members = {**_members(taken[0]), "boot/derived/extra.boot.json": b"{}\n"}
    members[backup.SUMS] = "".join(
        f"{hashlib.sha256(body).hexdigest()}  {name}\n" for name, body in sorted(members.items()) if name != backup.SUMS
    ).encode()
    stray = _repack(tmp_path / "stray.tar.zst", [_file(n, b) for n, b in members.items()])
    with pytest.raises(backup.BackupError, match="no component the manifest includes names it"):
        backup.verify(stray, expected_digest=None)


@pytest.mark.spec("req-tap-backup-output-4")
def test_a_kill_while_recovery_puts_the_pair_back_keeps_the_old_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Recovery itself killed after its first put-back: the next recovery still ends with the old pair."""
    name = f"tap-backup-{GRID_ID}-20261222T000000Z"
    out = backup.Output(tmp_path, name)
    out.staging.mkdir()
    (out.staging / backup.STAGING_MARKER).write_text(f"{name}\n{backup.PHASE_SIDECAR}\n")
    out.previous(out.archive).write_bytes(b"old archive")
    out.previous(out.sidecar).write_bytes(b"old digest")
    out.sidecar.write_bytes(b"new digest, archive never arrived")
    real_rename = Path.rename
    renames: list[Path] = []

    def killed_on_the_second(self: Path, target: Any) -> Any:
        renames.append(self)
        if len(renames) == 2:
            raise KeyboardInterrupt
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", killed_on_the_second)
    with pytest.raises(KeyboardInterrupt):
        backup.prepare_output(tmp_path)
    monkeypatch.setattr(Path, "rename", real_rename)
    backup.prepare_output(tmp_path)
    assert (out.archive.read_bytes(), out.sidecar.read_bytes()) == (b"old archive", b"old digest")
    assert _left(tmp_path) == sorted([out.archive.name, out.sidecar.name])


@pytest.mark.spec("req-tap-backup-verify-1")
def test_verify_refuses_the_dump_filed_under_another_component(taken: tuple[Path, list[str]], tmp_path: Path) -> None:
    """The dump listed only under the history component, with db omitted: its check would be skipped."""
    members = _members(taken[0])
    manifest = json.loads(members[backup.MANIFEST])
    manifest["contents"]["db"] = {"state": "omitted", "by": "request", "note": "--only files"}
    manifest["contents"]["db-history-data"] = {"state": "included", "members": [backup.DUMP, backup.TOC]}
    members[backup.MANIFEST] = (json.dumps(manifest) + "\n").encode()
    members[backup.SUMS] = "".join(
        f"{hashlib.sha256(body).hexdigest()}  {name}\n" for name, body in sorted(members.items()) if name != backup.SUMS
    ).encode()
    misfiled = _repack(tmp_path / "misfiled.tar.zst", [_file(n, b) for n, b in members.items()])
    with pytest.raises(backup.BackupError, match="component 'db' does not include it"):
        backup.verify(misfiled, expected_digest=None)


@pytest.mark.spec("req-tap-backup-env-4")
def test_the_profile_archived_is_the_profile_scanned(
    django_db_blocker: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An edit to the profile during the capture never reaches the archive: one read, scanned and kept."""
    profile = tmp_path / "core_dev.boot.json"
    original = (REPO_ROOT / "boot" / "core_dev.boot.json").read_bytes()
    profile.write_bytes(original)
    monkeypatch.setattr(backup, "boot_profiles", lambda _id: [(backup.PROFILE, profile)])
    real = backup.capture_database
    leak_canary = "AKIA" + "Q" * 16

    def edited_during(*args: Any, **kwargs: Any) -> Any:
        profile.write_text(f'{{"key": "{leak_canary}"}}\n')
        return real(*args, **kwargs)

    monkeypatch.setattr(backup, "capture_database", edited_during)
    out = tmp_path / "out"
    out.mkdir()
    with django_db_blocker.unblock():
        args = backup.build_parser().parse_args(["create", *DECLARED, "--only", "db", "--output", str(out)])
        environ = _environ()
        archive = backup.create(backup.plan_create(args, environ), environ, ["test"], print_=lambda _line: None)
    assert _members(archive)[backup.PROFILE] == original


@pytest.mark.spec("req-tap-backup-consistency-4")
def test_a_web_running_an_older_image_is_refused_before_anything_stops(tmp_path: Path) -> None:
    wrapper, calls = _wrapper(tmp_path, services="web db", run_output="unused", running_image="sha256:older")
    done = _run_wrapper(wrapper, tmp_path / "out")
    assert done.returncode == 1
    assert "sha256:older" in done.stderr and "sha256:web-image" in done.stderr
    assert "scripts/dc up -d web" in done.stderr and "nothing was stopped" in done.stderr
    logged = calls.read_text().splitlines()
    assert not any(line.startswith(("stop", "run ", "start")) for line in logged)


@pytest.mark.spec("req-tap-backup-consistency-4")
def test_a_web_container_that_cannot_be_inspected_is_refused_before_anything_stops(tmp_path: Path) -> None:
    wrapper, calls = _wrapper(tmp_path, services="web db", run_output="unused", running_image="FAIL")
    done = _run_wrapper(wrapper, tmp_path / "out")
    assert done.returncode == 1
    assert "cannot read which image the web container runs" in done.stderr and "nothing was stopped" in done.stderr
    assert not any(line.startswith(("stop", "run ", "start")) for line in calls.read_text().splitlines())


@pytest.mark.spec("req-tap-backup-output-4")
def test_a_replace_stopped_between_its_two_moves_keeps_the_old_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stopped after the old archive moved aside, before the old digest did: both old files survive."""
    out = _replace_scene(tmp_path)
    real_rename = Path.rename

    def stopped_at_the_digest(self: Path, target: Any) -> Any:
        if self == out.sidecar and Path(target) == out.previous(out.sidecar):
            raise KeyboardInterrupt
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", stopped_at_the_digest)
    with pytest.raises(KeyboardInterrupt):
        backup.publish(out, replace=True, digest_doc=b"new digest")
    assert (out.archive.read_bytes(), out.sidecar.read_bytes()) == (b"old archive", b"old digest")


def _replace_scene(tmp_path: Path, *, old_digest: bool = True) -> backup.Output:
    name = f"tap-backup-{GRID_ID}-20261222T000000Z"
    out = backup.Output(tmp_path, name)
    out.staging.mkdir()
    (out.staging / backup.STAGING_MARKER).write_text(name + "\n")
    out.archive.write_bytes(b"old archive")
    if old_digest:
        out.sidecar.write_bytes(b"old digest")
    out.partial(out.archive).write_bytes(b"new archive")
    return out


@pytest.mark.spec("req-tap-backup-output-4")
def test_a_replace_stopped_just_after_moving_the_old_digest_puts_it_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stopped after the old digest's rename completed but before it was recorded: both old files return."""
    out = _replace_scene(tmp_path)
    real_rename = Path.rename

    def stopped_after(self: Path, target: Any) -> Any:
        done = real_rename(self, target)
        if self == out.sidecar and Path(target) == out.previous(out.sidecar):
            raise KeyboardInterrupt
        return done

    monkeypatch.setattr(Path, "rename", stopped_after)
    with pytest.raises(KeyboardInterrupt):
        backup.publish(out, replace=True, digest_doc=b"new digest")
    assert (out.archive.read_bytes(), out.sidecar.read_bytes()) == (b"old archive", b"old digest")
    assert not out.previous(out.archive).exists() and not out.previous(out.sidecar).exists()


@pytest.mark.spec("req-tap-backup-output-4")
def test_replacing_an_archive_that_had_no_digest_never_pairs_it_with_the_new_one(tmp_path: Path) -> None:
    out = _replace_scene(tmp_path, old_digest=False)
    with pytest.raises(backup.BackupError, match="archive-rename"):
        backup.publish(out, replace=True, digest_doc=b"new digest", fail_at="archive-rename")
    assert out.archive.read_bytes() == b"old archive"
    assert not out.sidecar.exists()


@pytest.mark.spec("req-tap-backup-output-4")
def test_a_stale_previous_digest_never_costs_the_live_one(tmp_path: Path) -> None:
    """A .previous digest left by something else is not a sign this call published the final one."""
    out = _replace_scene(tmp_path, old_digest=False)
    out.sidecar.write_bytes(b"old digest")
    out.previous(out.sidecar).write_bytes(b"stale digest")
    with pytest.raises(backup.BackupError, match="sidecar-rename"):
        backup.publish(out, replace=False, digest_doc=b"new digest", fail_at="sidecar-rename")
    assert (out.archive.read_bytes(), out.sidecar.read_bytes()) == (b"old archive", b"old digest")


def _recover_after_kill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, out: backup.Output, at: str) -> None:
    """Run publish() until the rename ``at`` has happened, then die as a SIGKILL would: no rollback."""
    real_rename = Path.rename

    class Killed(BaseException):
        pass

    def killed(self: Path, target: Any) -> Any:
        done = real_rename(self, target)
        if Path(target) == getattr(out, at):
            raise Killed
        return done

    monkeypatch.setattr(Path, "rename", killed)
    monkeypatch.setattr(Path, "unlink", lambda *_a, **_k: (_ for _ in ()).throw(Killed()))  # no rollback runs
    with pytest.raises(Killed):
        backup.publish(out, replace=True, digest_doc=b"new digest")
    monkeypatch.undo()
    backup.prepare_output(tmp_path)


@pytest.mark.spec("req-tap-backup-output-4")
def test_recovery_after_a_kill_never_pairs_a_digestless_archive_with_the_new_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Old archive, no old digest, killed once the new digest is under its final name."""
    out = _replace_scene(tmp_path, old_digest=False)
    _recover_after_kill(tmp_path, monkeypatch, out, "sidecar")
    assert out.archive.read_bytes() == b"old archive"
    assert _left(tmp_path) == [out.archive.name]


@pytest.mark.spec("req-tap-backup-output-4")
def test_recovery_keeps_the_live_digest_beside_a_stale_previous_one(tmp_path: Path) -> None:
    """Killed after moving the old archive aside, with a stale .previous digest about: the old pair returns."""
    out = _replace_scene(tmp_path)
    out.archive.rename(out.previous(out.archive))
    out.previous(out.sidecar).write_bytes(b"stale digest")
    backup.prepare_output(tmp_path)
    assert (out.archive.read_bytes(), out.sidecar.read_bytes()) == (b"old archive", b"old digest")


@pytest.mark.spec("req-tap-backup-output-4")
def test_recovery_removes_the_digest_of_a_first_capture_that_never_arrived(tmp_path: Path) -> None:
    """A first capture killed between its two renames: no orphan digest survives (was mop-up 1a)."""
    name = f"tap-backup-{GRID_ID}-20261222T000000Z"
    out = backup.Output(tmp_path, name)
    out.staging.mkdir()
    (out.staging / backup.STAGING_MARKER).write_text(f"{name}\n{backup.PHASE_SIDECAR}\n")
    out.sidecar.write_bytes(b"new digest")
    out.partial(out.archive).write_bytes(b"new archive")
    backup.prepare_output(tmp_path)
    assert _left(tmp_path) == []


@pytest.mark.spec("req-tap-backup-output-4")
@pytest.mark.parametrize("restores_before_the_kill", [1, 2])
def test_a_kill_during_publish_rollback_keeps_the_old_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restores_before_the_kill: int
) -> None:
    """publish() fails at the archive, and is killed while its rollback puts the old pair back."""
    out = _replace_scene(tmp_path)
    real_rename = Path.rename
    restores: list[Path] = []

    class Killed(BaseException):
        pass

    def killed_while_restoring(self: Path, target: Any) -> Any:
        done = real_rename(self, target)
        if self.name.endswith(".previous"):
            restores.append(self)
            if len(restores) == restores_before_the_kill:
                raise Killed
        return done

    monkeypatch.setattr(Path, "rename", killed_while_restoring)
    with pytest.raises(Killed):
        backup.publish(out, replace=True, digest_doc=b"new digest", fail_at="archive-rename")
    monkeypatch.undo()
    backup.prepare_output(tmp_path)
    assert (out.archive.read_bytes(), out.sidecar.read_bytes()) == (b"old archive", b"old digest")
    assert _left(tmp_path) == sorted([out.archive.name, out.sidecar.name])


def _killed_mid_publish(directory: Path) -> backup.Output:
    """The on-disk state of a --replace killed once its new sidecar was under the final name."""
    name = f"tap-backup-{GRID_ID}-20261222T000000Z"
    out = backup.Output(directory, name)
    out.staging.mkdir(parents=True)
    (out.staging / backup.STAGING_MARKER).write_text(f"{name}\n{backup.PHASE_SIDECAR}\n")
    out.previous(out.archive).write_bytes(b"old archive")
    out.previous(out.sidecar).write_bytes(b"old digest")
    out.sidecar.write_bytes(b"new digest")
    out.partial(out.archive).write_bytes(b"new archive, never published")
    return out


class _Killed(BaseException):
    pass


def _recover_killed_after(directory: Path, monkeypatch: pytest.MonkeyPatch, step: int) -> bool:
    """Run recovery, killing it just after its ``step``-th file operation. True when it was killed."""
    count = [0]
    originals = {name: getattr(Path, name) for name in ("rename", "replace", "unlink")}

    def counted(name: str) -> Any:
        def operation(self: Path, *args: Any, **kwargs: Any) -> Any:
            done = originals[name](self, *args, **kwargs)
            count[0] += 1
            if count[0] == step:
                raise _Killed
            return done

        return operation

    for name in originals:
        monkeypatch.setattr(Path, name, counted(name))
    try:
        backup.prepare_output(directory)
    except _Killed:
        return True
    finally:
        monkeypatch.undo()
    return False


@pytest.mark.spec("req-tap-backup-output-4")
def test_recovery_killed_at_every_step_twice_over_ends_with_the_old_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The shared rollback is idempotent: kill recovery after any step, then the next one after any step."""
    first = 1
    while True:
        second = 1
        while True:
            directory = tmp_path / f"k{first}-{second}"
            out = _killed_mid_publish(directory)
            killed_first = _recover_killed_after(directory, monkeypatch, first)
            killed_second = killed_first and _recover_killed_after(directory, monkeypatch, second)
            backup.prepare_output(directory)
            assert (out.archive.read_bytes(), out.sidecar.read_bytes()) == (b"old archive", b"old digest"), (
                first,
                second,
            )
            assert _left(directory) == sorted([out.archive.name, out.sidecar.name]), (first, second)
            if not killed_second:
                break
            second += 1
        if not killed_first:
            break
        first += 1
    assert first > 3  # the scene really exercised several steps


# --- phase 2a: the installation volume, the secrets inventory and file logs --------------------------

#: Planted where nothing may carry them out: role passwords, the secret key, envelope values.
_OWNER_CANARY = "owner-canary-" + secrets.token_hex(8)
_SEARCH_CANARY = "search-canary-" + secrets.token_hex(8)
_KEY_CANARY = "key-canary-" + secrets.token_hex(8)
_VALUE_CANARY = "value-canary-" + secrets.token_hex(8)
_MINTED_CANARY = "minted-canary-" + secrets.token_hex(8)
_CANARIES = (_OWNER_CANARY, _SEARCH_CANARY, _KEY_CANARY, _VALUE_CANARY, _MINTED_CANARY)


def _envelope(scope: str, key: str, kind: str, data: dict[str, Any], **metadata: Any) -> str:
    return json.dumps({"scope": scope, "key": key, "kind": kind, "description": "", "data": data,
                       "metadata": metadata})  # fmt: skip


def _scene(root: Path, **identity_extra: Any) -> dict[str, str]:
    """An activated installation (operator_sso declares mint/mint), a secrets root, and file logs."""
    volume = root / "installation"
    (volume / "secrets" / "auth").mkdir(parents=True)
    (volume / installation_identity.IDENTITY_FILE).write_text(json.dumps({
        "schema": installation_identity.STATE_SCHEMA, "status": "active", "grid_id": GRID_ID,
        "activation_id": str(uuid.uuid7()), "secret_key": _KEY_CANARY, "owner_password": _OWNER_CANARY,
        "search_password": _SEARCH_CANARY, "progress": {"activate": "done", "finish": "done"},
        "first_login": "issued", **identity_extra,
    }))  # fmt: skip
    (volume / "secrets" / "auth" / "oidc-signing.secret.json").write_text(
        _envelope("auth", "oidc-signing", "oidc_signing_key", {"pem": _MINTED_CANARY})
    )
    store = root / "secrets"
    (store / "auth").mkdir(parents=True)
    (store / "auth" / "example-google.secret.json").write_text(
        _envelope("auth", "example-google", "oauth_client", {"client_secret": _VALUE_CANARY})
    )
    (store / "cloud.secret.json").write_text(
        _envelope("aws", "cloud", "api_token", {}, source="aws_secrets_manager", source_ref={"secret_id": "tap/x"})
    )
    (store / "broken.secret.json").write_text("{not json")
    os.chmod(store / "auth" / "example-google.secret.json", 0o600)
    logs = root / "logs"
    (logs / "boot").mkdir(parents=True)
    (logs / "spawn.log").write_text("spawned\n")
    (logs / "boot" / "0001.boot-record.json").write_text('{"run": 1}\n')
    (logs / "boot" / "notes.txt").write_text("not a record\n")
    return _environ(TAP_BOOT_PROFILE="operator_sso", TAP_INSTALLATION_DIR=str(volume), TAP_SECRETS_ROOT=str(store))


def _create_files(
    root: Path, environ: dict[str, str], monkeypatch: pytest.MonkeyPatch, *extra: str
) -> Path:
    monkeypatch.setattr(backup, "LOGS_DIR", root / "logs")
    if "TAP_SECRETS_ROOT" in environ:  # tap.secrets_root reads the process environment
        monkeypatch.setenv("TAP_SECRETS_ROOT", environ["TAP_SECRETS_ROOT"])
    args = backup.build_parser().parse_args(["create", *DECLARED, *ONLY_FILES, "--output", str(root / "out"), *extra])
    return backup.create(backup.plan_create(args, environ), environ, ["test"], print_=lambda _l: None)


@pytest.fixture
def files_taken(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, dict[str, bytes], dict[str, Any]]:
    archive = _create_files(tmp_path, _scene(tmp_path), monkeypatch)
    members = _members(archive)
    return archive, members, json.loads(members[backup.MANIFEST])


@pytest.mark.spec("req-tap-backup-forensic-default-5")
@pytest.mark.spec("req-tap-backup-installation-1")
@pytest.mark.spec("req-tap-backup-logs-1")
@pytest.mark.spec("req-tap-backup-manifest-1")
def test_only_files_takes_the_installation_the_inventory_and_the_logs(
    files_taken: tuple[Path, dict[str, bytes], dict[str, Any]],
) -> None:
    archive, members, manifest = files_taken
    backup.validate_manifest(manifest)
    assert backup.DUMP not in members and backup.TOC not in members
    contents = manifest["contents"]
    for name in ("db", "db-history-data", "db-transient-data"):
        assert contents[name] == {"state": "omitted", "by": "request", "note": "--only files"}
    for name in ("file-store", "plugin-data", "local-plugins"):
        assert contents[name] == {"state": "omitted", "by": "request", "note": f"--skip {name}"}
    assert contents["installation"] == {"state": "included", "members": [backup.IDENTITY_MEMBER]}
    assert contents["secrets-inventory"] == {"state": "included", "members": [backup.SECRETS_INVENTORY]}
    assert sorted(contents["logs"]["members"]) == ["boot/runs/0001.boot-record.json", "logs/boot/notes.txt",
                                                   "logs/spawn.log"]  # fmt: skip
    assert members["logs/spawn.log"] == b"spawned\n"
    identity = json.loads(members[backup.IDENTITY_MEMBER])
    assert set(identity) == {"schema", "grid_id", "activation_id", "status"}
    assert identity["grid_id"] == GRID_ID
    assert manifest["instance"]["installation"] == {
        "status": "active", "progress": {"activate": "done", "finish": "done"}, "first_login": "issued",
        "minted_secrets": ["auth:oidc-signing:oidc_signing_key"],
    }  # fmt: skip
    assert manifest["instance"]["tables"] is None and manifest["acquisition"]["db_snapshot_at"] is None
    report = backup.verify(archive, expected_digest=None)
    assert report.database_included is False


@pytest.mark.spec("req-tap-backup-installation-2")
@pytest.mark.spec("req-tap-backup-installation-3")
@pytest.mark.spec("req-tap-backup-secrets-1")
def test_no_role_password_key_or_value_leaves_with_the_archive(
    files_taken: tuple[Path, dict[str, bytes], dict[str, Any]],
) -> None:
    archive, members, _manifest = files_taken
    for name, body in members.items():
        for canary in _CANARIES:
            assert canary.encode() not in body, (name, canary[:12])
    assert not [n for n in members if n.startswith(("installation/secrets/", "secrets/envelopes/"))]
    assert not any(scan_text(body.decode("utf-8", "replace"), path=n) for n, body in members.items())
    assert archive.stat().st_size > 0


@pytest.mark.spec("req-tap-backup-secrets-2")
@pytest.mark.spec("req-tap-backup-secrets-3")
@pytest.mark.spec("req-tap-backup-secrets-5")
@pytest.mark.spec("req-tap-backup-secrets-7")
def test_the_inventory_names_every_envelope_and_no_value(
    files_taken: tuple[Path, dict[str, bytes], dict[str, Any]],
) -> None:
    _archive, members, manifest = files_taken
    inventory = json.loads(members[backup.SECRETS_INVENTORY])
    by_path = {e["path"]: e for e in inventory["entries"]}
    assert set(by_path) == {"auth/example-google.secret.json", "cloud.secret.json", "broken.secret.json"}
    google = by_path["auth/example-google.secret.json"]
    assert google == {"scope": "auth", "key": "example-google", "kind": "oauth_client", "source": "disk",
                      "form": "value", "mode": "0600", "path": "auth/example-google.secret.json"}  # fmt: skip
    assert by_path["cloud.secret.json"]["form"] == "pointer"
    assert by_path["cloud.secret.json"]["source"] == "aws_secrets_manager"
    assert by_path["broken.secret.json"]["form"] == "unreadable"
    # Nothing derived from a value: every field of an entry is one of these.
    assert all(set(e) == {"scope", "key", "kind", "path", "mode", "source", "form"} for e in inventory["entries"])
    assert inventory["declared"] == [
        {"scope": "auth", "key": "example-google", "kind": inventory["declared"][0]["kind"], "source": "disk",
         "present": True},
    ]  # fmt: skip
    assert inventory["values_included"] is False
    assert backup.DEV_CREDENTIALS_FILE in inventory["never_included"]
    assert manifest["instance"]["secrets"] == {
        "value": 1, "pointer": 1, "unreadable": 1, "travelled": {"value": 0, "pointer": 0}
    }
    assert manifest["contents"]["dev-credentials"]["by"] == "default"


@pytest.mark.spec("req-tap-backup-installation-4")
@pytest.mark.parametrize("extra", [{"recovery_code": "x"}, {"zzz_future": 1, "aaa_future": 2}])
def test_an_identity_field_no_rule_classifies_is_refused_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: dict[str, Any]
) -> None:
    with pytest.raises(backup.Refused) as caught:
        _create_files(tmp_path, _scene(tmp_path, **extra), monkeypatch)
    for name in extra:
        assert name in str(caught.value)
    assert not (tmp_path / "out").exists()


@pytest.mark.spec("req-tap-backup-installation-5")
@pytest.mark.parametrize("damage", ["absent", "inactive", "unset"])
def test_a_minted_identity_without_an_active_volume_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    environ = _scene(tmp_path)
    identity = tmp_path / "installation" / installation_identity.IDENTITY_FILE
    if damage == "absent":
        identity.unlink()
    elif damage == "inactive":
        identity.write_text(json.dumps({**json.loads(identity.read_text()), "status": "pending"}))
    else:
        del environ["TAP_INSTALLATION_DIR"]
    # The source read refuses first today; the capture refuses on its own too, for a volume that changes.
    with pytest.raises((backup.Refused, backup.BackupError)):
        _create_files(tmp_path, environ, monkeypatch)
    source = backup.Source(GRID_ID, "operator_sso", "postgresql://x", "test")
    with pytest.raises(backup.Refused, match="operator_sso"):
        backup.read_installation(environ, source.profile_id, source.grid_id)


@pytest.mark.spec("req-tap-backup-installation-5")
def test_an_environment_declared_instance_has_no_installation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A volume left mounted from another installation is not this instance's identity: never read."""
    environ = _scene(tmp_path)  # the populated volume stays mounted
    environ["TAP_BOOT_PROFILE"] = "core_dev"
    members = _members(_create_files(tmp_path, environ, monkeypatch))
    manifest = json.loads(members[backup.MANIFEST])
    assert backup.IDENTITY_MEMBER not in members
    assert manifest["contents"]["installation"] == {"state": "none-exists"}
    assert manifest["instance"]["installation"] is None


@pytest.mark.spec("req-tap-backup-forensic-default-2")
def test_skip_logs_is_recorded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    members = _members(_create_files(tmp_path, _scene(tmp_path), monkeypatch, "--skip", "logs"))
    assert not [n for n in members if n.startswith(("logs/", "boot/runs/"))]
    manifest = json.loads(members[backup.MANIFEST])
    assert manifest["contents"]["logs"] == {"state": "omitted", "by": "request", "note": "--skip logs"}


@pytest.mark.spec("req-tap-backup-secrets-6")
@pytest.mark.parametrize(
    ("name", "body", "said"),
    [
        ("stray.secret.json", "{}", "secret-store file name"),
        ("boot/admin.dev-passkey.json", "{}", "secret-store file name"),
        (".dev-credentials", "admin", "secret-store file name"),
        ("leaked.log", "token=" + "AKIA" + "Q" * 16 + "\n", "looks like a credential"),
        ("renamed.json", _envelope("a", "b", "c", {"v": 1}), "secret envelope under another name"),
        ("renamed.log", _envelope("a", "b", "c", {"v": 1}), "secret envelope under another name"),
    ],
)
def test_the_leak_gate_stops_the_archive_naming_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, body: str, said: str
) -> None:
    environ = _scene(tmp_path)
    (tmp_path / "logs" / name).write_text(body)
    with pytest.raises(backup.BackupError) as caught:
        _create_files(tmp_path, environ, monkeypatch)
    message = str(caught.value)
    assert said in message and "logs" in message and PurePosixPath(name).name in message
    assert "Q" * 16 not in message
    assert not (tmp_path / "out").exists() or _left(tmp_path / "out") == []


@pytest.mark.spec("req-tap-backup-installation-3")
def test_a_role_password_anywhere_stops_the_archive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    environ = _scene(tmp_path)
    (tmp_path / "logs" / "debug.log").write_text(f"connected with {_OWNER_CANARY}\n")
    with pytest.raises(backup.BackupError, match="logs/debug.log contains an installation role password"):
        _create_files(tmp_path, environ, monkeypatch)
    assert _left(tmp_path / "out") == []


@pytest.mark.parametrize("kind", ["file", "directory"])
def test_a_link_under_logs_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    environ = _scene(tmp_path)
    target = tmp_path / "secrets" if kind == "directory" else tmp_path / "secrets" / "cloud.secret.json"
    (tmp_path / "logs" / "linked").symlink_to(target)
    with pytest.raises(backup.Refused, match="logs/linked is a link"):
        _create_files(tmp_path, environ, monkeypatch)


def test_verify_requires_the_identity_when_the_installation_is_included(
    files_taken: tuple[Path, dict[str, bytes], dict[str, Any]], tmp_path: Path
) -> None:
    _archive, members, _manifest = files_taken
    del members[backup.IDENTITY_MEMBER]
    members[backup.SUMS] = "".join(
        f"{hashlib.sha256(body).hexdigest()}  {name}\n" for name, body in sorted(members.items()) if name != backup.SUMS
    ).encode()
    stripped = _repack(tmp_path / "stripped.tar.zst", [_file(n, b) for n, b in members.items()])
    with pytest.raises(backup.BackupError, match="component 'installation' is included but lacks"):
        backup.verify(stripped, expected_digest=None)


def test_no_secrets_root_is_said_not_guessed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    environ = _scene(tmp_path)
    del environ["TAP_SECRETS_ROOT"]
    monkeypatch.delenv("TAP_SECRETS_ROOT", raising=False)
    inventory = json.loads(_members(_create_files(tmp_path, environ, monkeypatch))[backup.SECRETS_INVENTORY])
    assert inventory["root"] is None and inventory["root_present"] is False and inventory["entries"] == []
    assert inventory["declared"][0]["present"] is False


def test_a_link_as_the_logs_directory_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    environ = _scene(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    (tmp_path / "logs").rename(elsewhere)
    (tmp_path / "logs").symlink_to(elsewhere)
    with pytest.raises(backup.Refused, match="logs/ is a link"):
        _create_files(tmp_path, environ, monkeypatch)


@pytest.mark.spec("req-tap-backup-secrets-6")
def test_the_manifest_passes_the_leak_gate_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    environ = _scene(tmp_path)
    monkeypatch.setattr(backup, "LOGS_DIR", tmp_path / "logs")
    monkeypatch.setenv("TAP_SECRETS_ROOT", environ["TAP_SECRETS_ROOT"])
    reason = "rotating " + "AKIA" + "Q" * 16
    args = backup.build_parser().parse_args(
        ["create", "--reason", reason, *DECLARED[2:], *ONLY_FILES, "--output", str(tmp_path / "out")]
    )
    with pytest.raises(backup.BackupError, match="manifest: MANIFEST.json holds what looks like a credential") as caught:
        backup.create(backup.plan_create(args, environ), environ, ["test"], print_=lambda _l: None)
    assert "Q" * 16 not in str(caught.value)
    assert _left(tmp_path / "out") == []



@pytest.mark.spec("req-tap-backup-logs-1")
def test_a_log_swapped_for_a_link_after_it_was_listed_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The race the link checks alone miss: listed as a regular file, a link by the time it is opened."""
    environ = _scene(tmp_path)
    # Only the secret key: no role password, so the role-password backstop cannot stand in for the open.
    identity = tmp_path / "key-only.json"
    identity.write_text(json.dumps({"secret_key": _KEY_CANARY}))
    victim = tmp_path / "logs" / "spawn.log"
    real = backup._RUN_RECORD

    class SwapsOnMatch:
        """Hooked between the walk and the open: the reader matches the name, then opens it."""

        def fullmatch(self, rel: str) -> Any:
            if rel == "spawn.log" and not victim.is_symlink():
                victim.unlink()
                victim.symlink_to(identity)
            return real.fullmatch(rel)

    monkeypatch.setattr(backup, "_RUN_RECORD", SwapsOnMatch())
    with pytest.raises(backup.Refused, match="logs/spawn.log is a link"):
        _create_files(tmp_path, environ, monkeypatch)
    assert not (tmp_path / "out").exists()


def test_a_fifo_under_logs_is_refused_without_waiting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    environ = _scene(tmp_path)
    os.mkfifo(tmp_path / "logs" / "pipe")
    with pytest.raises(backup.Refused, match="logs/pipe is not a regular file"):
        _create_files(tmp_path, environ, monkeypatch)


@pytest.mark.spec("req-tap-backup-logs-1")
@pytest.mark.spec("req-tap-backup-secrets-2")
@pytest.mark.parametrize(("tree", "named"), [("logs", "logs: sealed"), ("secrets", "secrets root: sealed")])
def test_a_directory_that_cannot_be_read_stops_the_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tree: str, named: str
) -> None:
    """Never a silently shorter inventory: the unreadable directory is named."""
    environ = _scene(tmp_path)
    sealed = tmp_path / tree / "sealed"
    sealed.mkdir()
    (sealed / "hidden.secret.json" if tree == "secrets" else sealed / "hidden.log").write_text("{}")
    sealed.chmod(0)
    try:
        with pytest.raises(backup.BackupError, match=named):
            _create_files(tmp_path, environ, monkeypatch)
    finally:
        sealed.chmod(0o700)


# =============================================================================
# Phase 2b: the file store (req-tap-backup-file-store) and the files-only database read
# =============================================================================


def _live_store(root: Path, *bodies: bytes) -> tuple[Any, list[dict[str, Any]]]:
    """A live store with one object per body; returns it and a database reference to each object."""
    import io
    import uuid

    from tap_files.store.layout import urn
    from tap_files.store.local import LocalBackend

    root.mkdir(parents=True)
    live = LocalBackend(root)
    live.initialise()
    refs = []
    for body in bodies:
        entity = str(uuid.uuid4())
        live.create(urn(entity), "report.txt", io.BytesIO(body), "test")
        refs.append({"entity_id": entity, "version": 1, "sha256": hashlib.sha256(body).hexdigest()})
    return live, refs


@pytest.mark.spec("req-tap-backup-file-store-1")
@pytest.mark.spec("req-tap-backup-file-store-3")
def test_the_store_is_copied_checked_and_resolved(tmp_path: Path) -> None:
    import io

    from tap_files.store.layout import urn
    from tap_files.store.local import LocalBackend

    live, refs = _live_store(tmp_path / "store", b"first", b"second")
    later = "urn:uuid:" + "0" * 8 + "-0000-4000-8000-" + "0" * 12
    live.create(later, "later.txt", io.BytesIO(b"written after the read"), "test")
    copy = backup.copy_file_store(tmp_path / "store", tmp_path / "files", refs)
    assert copy.objects == 3 and copy.referenced == 2
    assert copy.after_snapshot == [later]
    copied = LocalBackend(tmp_path / "files")
    for ref in refs:
        assert copied.verify(urn(ref["entity_id"]), deep=True).ok
    assert all(m.startswith("files/ocfl/") for m in copy.members)
    assert "files/ocfl/0=ocfl_1.1" in copy.members
    assert all((tmp_path / m).is_file() for m in copy.members)


@pytest.mark.spec("req-tap-backup-file-store-1")
def test_a_referenced_object_missing_from_the_store_refuses(tmp_path: Path) -> None:
    _live, refs = _live_store(tmp_path / "store", b"kept")
    missing = {"entity_id": "11111111-1111-4111-8111-111111111111", "version": 1, "sha256": "0" * 64}
    with pytest.raises(backup.BackupError, match="11111111-1111-4111-8111-111111111111 has no object"):
        backup.copy_file_store(tmp_path / "store", tmp_path / "files", [*refs, missing])


@pytest.mark.spec("req-tap-backup-file-store-1")
def test_a_reference_whose_digest_differs_refuses(tmp_path: Path) -> None:
    _live, refs = _live_store(tmp_path / "store", b"kept")
    with pytest.raises(backup.BackupError, match="does not resolve to its recorded digest"):
        backup.copy_file_store(tmp_path / "store", tmp_path / "files", [{**refs[0], "sha256": "f" * 64}])
    with pytest.raises(backup.BackupError, match="does not resolve to its recorded digest"):
        backup.copy_file_store(tmp_path / "store", tmp_path / "files2", [{**refs[0], "version": 2}])


@pytest.mark.spec("req-tap-backup-file-store-2")
def test_a_version_moved_in_before_the_root_inventory_is_copied_with_its_own_pair(tmp_path: Path) -> None:
    """A writer between moving a version in and replacing the root inventory: the version's own pair is
    already written (the store writes it first), so that version is the head and the copy is one set."""
    import io
    import shutil as sh

    from tap_files.store.layout import object_path, urn
    from tap_files.store.local import LocalBackend

    live, refs = _live_store(tmp_path / "store", b"v1 body")
    identifier = urn(refs[0]["entity_id"])
    live.add_version(identifier, 1, "report.txt", io.BytesIO(b"v2 body"), "test")
    objdir = live.ocfl / object_path(identifier)
    for name in ("inventory.json", "inventory.json.sha256"):
        sh.copy(objdir / "v1" / name, objdir / name)
    copy = backup.copy_file_store(tmp_path / "store", tmp_path / "files", refs)
    assert LocalBackend(tmp_path / "files").verify(identifier, deep=True).ok
    assert any("/v2/" in m for m in copy.members)


@pytest.mark.parametrize("damage", ["sidecar missing", "inventory altered"])
def test_a_damaged_newest_version_refuses_rather_than_falling_back(tmp_path: Path, damage: str) -> None:
    """tap#2143: the store writes a version's own inventory pair before moving the version in, so a listed
    version without a valid pair is damage. It refuses, naming the version, rather than an older version
    being sealed in its place with nothing recorded (an unreferenced version would otherwise be lost)."""
    import io

    from tap_files.store.layout import object_path, urn

    live, refs = _live_store(tmp_path / "store", b"v1 body")
    identifier = urn(refs[0]["entity_id"])
    live.add_version(identifier, 1, "report.txt", io.BytesIO(b"v2 body"), "test")
    v2 = live.ocfl / object_path(identifier) / "v2"
    if damage == "sidecar missing":
        (v2 / "inventory.json.sha256").unlink()
    else:
        (v2 / "inventory.json").chmod(0o644)
        (v2 / "inventory.json").write_bytes((v2 / "inventory.json").read_bytes() + b" ")
    with pytest.raises(backup.BackupError, match=r"/v2, the newest version of urn:uuid:[0-9a-f-]+, has no complete"):
        backup.copy_file_store(tmp_path / "store", tmp_path / "files", refs)


@pytest.mark.spec("req-tap-backup-file-store-2")
def test_a_committed_later_version_is_copied_whole(tmp_path: Path) -> None:
    import io

    from tap_files.store.layout import urn
    from tap_files.store.local import LocalBackend

    live, refs = _live_store(tmp_path / "store", b"v1 body")
    identifier = urn(refs[0]["entity_id"])
    live.add_version(identifier, 1, "report.txt", io.BytesIO(b"v2 body"), "test")
    copy = backup.copy_file_store(tmp_path / "store", tmp_path / "files", refs)
    assert LocalBackend(tmp_path / "files").verify(identifier, deep=True).ok
    assert any("/v2/" in m for m in copy.members) and copy.after_snapshot == []


@pytest.mark.spec("req-tap-backup-secrets-8")
def test_a_secret_store_name_in_the_store_refuses(tmp_path: Path) -> None:
    from tap_files.store.layout import object_path, urn

    live, refs = _live_store(tmp_path / "store", b"body")
    content = live.ocfl / object_path(urn(refs[0]["entity_id"])) / "v1" / "content"
    (content / "stray.secret.json").write_text("{}")
    with pytest.raises(backup.BackupError, match=r"stray\.secret\.json has a secret-store file name"):
        backup.copy_file_store(tmp_path / "store", tmp_path / "files", refs)


def test_a_link_in_the_store_refuses(tmp_path: Path) -> None:
    from tap_files.store.layout import object_path, urn

    live, refs = _live_store(tmp_path / "store", b"body")
    content = live.ocfl / object_path(urn(refs[0]["entity_id"])) / "v1" / "content"
    secret = tmp_path / "outside.key"
    secret.write_text("not for the archive")
    (content / "pointer").symlink_to(secret)
    with pytest.raises(backup.Refused, match="is a link"):
        backup.copy_file_store(tmp_path / "store", tmp_path / "files", refs)


def test_a_linked_object_directory_refuses(tmp_path: Path) -> None:
    from tap_files.store.layout import object_path, urn

    live, refs = _live_store(tmp_path / "store", b"body")
    objdir = live.ocfl / object_path(urn(refs[0]["entity_id"]))
    moved = tmp_path / "elsewhere"
    objdir.rename(moved)
    objdir.symlink_to(moved, target_is_directory=True)
    with pytest.raises((backup.Refused, backup.BackupError)):
        backup.copy_file_store(tmp_path / "store", tmp_path / "files", refs)


def test_no_store_and_no_references_is_none_exists(tmp_path: Path) -> None:
    assert backup.copy_file_store(None, tmp_path / "files", []).none_exists
    assert backup.copy_file_store(tmp_path / "empty", tmp_path / "files", []).none_exists


@pytest.mark.spec("req-tap-backup-file-store-1")
def test_references_with_no_store_refuse(tmp_path: Path) -> None:
    ref = {"entity_id": "11111111-1111-4111-8111-111111111111", "version": 1, "sha256": "0" * 64}
    with pytest.raises(backup.BackupError, match="refers to 1 file"):
        backup.copy_file_store(None, tmp_path / "files", [ref])


#: The backend's methods the backup may call (Q344b): it reads the store and checks its copy, nothing else.
_READ_ONLY_CALLS = {"identifiers", "verify"}


def test_backup_never_calls_a_write_method_of_the_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Q344b: statically, every method backup.py calls on a LocalBackend is a read; and at run time a
    copy succeeds with every write method of the backend replaced by one that fails."""
    import ast

    from tap_files.store.local import LocalBackend

    tree = ast.parse(Path(backup.__file__).read_text(encoding="utf-8"))
    bound: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            func = node.value.func
            if isinstance(func, ast.Name) and func.id == "LocalBackend":
                bound.update(t.id for t in node.targets if isinstance(t, ast.Name))
    called = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in bound:
            called.add(node.attr)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Call):
            func = node.value.func
            if isinstance(func, ast.Name) and func.id == "LocalBackend":
                called.add(node.attr)
    # Since tap#2150 nothing binds the live store (objects are listed through directory fds); the copy is
    # still checked with LocalBackend(dest).verify, so the scan must find that call.
    assert called, "the scan found no LocalBackend use; it must be looking at the wrong thing"
    methods = {name for name in vars(LocalBackend) if callable(getattr(LocalBackend, name))}
    assert called & methods <= _READ_ONLY_CALLS, sorted(called & methods)

    _live, refs = _live_store(tmp_path / "store", b"body")
    reads = _READ_ONLY_CALLS | {"__init__", "_object_dir", "_refuse_links", "_linked", "_read_pair", "_hash",
                                "_ancestors_through_ocfl"}

    def refuse(name: str) -> Any:
        def fail(*_a: Any, **_k: Any) -> Any:
            raise AssertionError(f"backup called LocalBackend.{name}")

        return fail

    for name in methods - reads:
        if not name.startswith("__"):
            monkeypatch.setattr(LocalBackend, name, refuse(name))
    assert backup.copy_file_store(tmp_path / "store", tmp_path / "files", refs).referenced == 1


@pytest.mark.spec("req-tap-backup-consistency-1")
def test_both_roads_read_the_database_through_one_function(
    django_db_blocker: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    real = backup._read_facts

    def recorded(cur: Any, **kwargs: Any) -> Any:
        calls.append("read")
        return real(cur, **kwargs)

    monkeypatch.setattr(backup, "_read_facts", recorded)
    with django_db_blocker.unblock():
        dumped = backup.capture_database(
            _test_database_url(), tmp_path / "tap.dump", exclude_history=False, exclude_transient=False
        )
        read = backup.read_database(_test_database_url())
    assert calls == ["read", "read"]
    assert read.migrations == dumped.migrations and read.keystones == dumped.keystones
    assert read.toc == "" and read.client_version == ""


def test_files_only_with_the_database_down_names_the_way_out() -> None:
    with pytest.raises(backup.BackupError) as caught:
        backup.read_database("postgresql://nobody@127.0.0.1:1/none?connect_timeout=2")
    assert "cannot connect to the database" in str(caught.value)
    assert "--skip file-store" in str(caught.value)


@pytest.mark.spec("req-tap-backup-forensic-default-5")
@pytest.mark.spec("req-tap-backup-consistency-1")
@pytest.mark.spec("req-tap-backup-secrets-8")
def test_only_files_takes_the_store_and_records_the_read(
    django_db_blocker: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _live, _refs = _live_store(tmp_path / "store", b"unreferenced in the test database")
    # core_dev reaches the test database with the environment's own URL; the scene's operator record would
    # build it from the fixture volume's canary password.
    environ = _environ(TAP_FILES_ROOT=str(tmp_path / "store"))
    (tmp_path / "logs").mkdir()
    monkeypatch.setattr(backup, "LOGS_DIR", tmp_path / "logs")
    monkeypatch.delenv("TAP_SECRETS_ROOT", raising=False)
    with django_db_blocker.unblock():
        args = backup.build_parser().parse_args(
            ["create", *DECLARED, "--only", "files", "--skip", "plugin-data", "--skip", "local-plugins",
             "--output", str(tmp_path / "out")]
        )  # fmt: skip
        archive = backup.create(backup.plan_create(args, environ), environ, ["test"], print_=lambda _l: None)
    members = _members(archive)
    manifest = json.loads(members[backup.MANIFEST])
    store = manifest["contents"]["file-store"]
    assert store["state"] == "included" and store["scanned"] == "names-only"
    assert store["objects"] == 1 and store["referenced"] == 0 and len(store["after_snapshot"]) == 1
    assert all(m in members for m in store["members"])
    acquisition, instance = manifest["acquisition"], manifest["instance"]
    assert acquisition["db_snapshot_at"] is None and acquisition["facts_read_at"]
    assert instance["migrations"] and instance["keystones"] is not None
    assert instance["postgres"]["pg_dump"] is None
    # PR #2140 round 1: the archive-wide scan sentence names the store's names-only exception.
    assert "the file store's objects, whose names alone were checked" in acquisition["leak_gate"]
    for name in ("postgres", "extensions", "migrations", "tables", "keystones"):
        assert name not in instance["unknown"]
    assert not backup.verify(archive, expected_digest=None).database_included


@pytest.mark.spec("req-tap-backup-file-store-1")
def test_a_corrupt_object_fails_the_stores_check_and_refuses(tmp_path: Path) -> None:
    from tap_files.store.layout import object_path, urn

    live, refs = _live_store(tmp_path / "store", b"original bytes")
    content = live.ocfl / object_path(urn(refs[0]["entity_id"])) / "v1" / "content"
    stored = next(content.iterdir())
    stored.chmod(0o640)
    stored.write_bytes(b"rotted bytes!!")
    stored.chmod(0o440)
    with pytest.raises(backup.BackupError, match="fails the store's check: .*does not match its digest"):
        backup.copy_file_store(tmp_path / "store", tmp_path / "files", refs)


def test_a_linked_version_directory_is_refused_before_any_read(tmp_path: Path) -> None:
    """PR #2140 round 1: the newest version's inventory is never read through a link."""
    from tap_files.store.layout import object_path, urn

    live, refs = _live_store(tmp_path / "store", b"body")
    objdir = live.ocfl / object_path(urn(refs[0]["entity_id"]))
    elsewhere = tmp_path / "elsewhere-v2"
    elsewhere.mkdir()
    (elsewhere / "inventory.json").write_text("{}")
    (objdir / "v2").symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(backup.Refused, match="v2 is not a real directory"):
        backup.copy_file_store(tmp_path / "store", tmp_path / "files", refs)


def test_a_fifo_in_an_inventorys_place_is_refused_not_waited_on(tmp_path: Path) -> None:
    """PR #2140 round 1: a FIFO where an inventory belongs refuses at once; the read never blocks."""
    from tap_files.store.layout import object_path, urn

    live, refs = _live_store(tmp_path / "store", b"body")
    v1 = live.ocfl / object_path(urn(refs[0]["entity_id"])) / "v1"
    (v1 / "inventory.json").chmod(0o640)
    (v1 / "inventory.json").unlink()
    os.mkfifo(v1 / "inventory.json")
    with pytest.raises(backup.Refused, match=r"v1/inventory\.json is not a regular file"):
        backup.copy_file_store(tmp_path / "store", tmp_path / "files", refs)


def test_a_linked_inventory_is_refused(tmp_path: Path) -> None:
    from tap_files.store.layout import object_path, urn

    live, refs = _live_store(tmp_path / "store", b"body")
    v1 = live.ocfl / object_path(urn(refs[0]["entity_id"])) / "v1"
    real = tmp_path / "real-inventory.json"
    real.write_bytes((v1 / "inventory.json").read_bytes())
    (v1 / "inventory.json").unlink()
    (v1 / "inventory.json").symlink_to(real)
    with pytest.raises(backup.Refused, match=r"v1/inventory\.json is a link"):
        backup.copy_file_store(tmp_path / "store", tmp_path / "files", refs)


def test_without_the_store_the_scan_sentence_claims_no_exception(
    files_taken: tuple[Path, dict[str, bytes], dict[str, Any]],
) -> None:
    _archive, _members_, manifest = files_taken
    assert manifest["contents"]["file-store"]["state"] == "omitted"
    assert "names alone" not in manifest["acquisition"]["leak_gate"]


def test_a_directory_swapped_for_a_link_after_the_check_brings_nothing_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR #2140 round 2: after an object's directories are opened, its parent tuple directory is swapped for a
    link to an outside tree holding a key. Every read is anchored to the opened directory fds, so nothing from
    outside the store lands in the copy. On the path-based reader this archived the outside key."""
    import shutil as sh

    from tap_files.store import inventory
    from tap_files.store.layout import object_path, urn

    live, refs = _live_store(tmp_path / "store", b"body")
    objdir = live.ocfl / object_path(urn(refs[0]["entity_id"]))
    third = objdir.parent
    outside = tmp_path / "outside" / third.name
    sh.copytree(third, outside)
    leak_canary = "outside-key-" + "Q" * 16
    (outside / objdir.name / "v1" / "content" / "stolen.key").write_text(leak_canary)
    real_parse = inventory.parse
    swapped: list[bool] = []

    def swaps_after_the_check(*args: Any) -> Any:
        """Hooked between opening the object and copying its versions."""
        if not swapped:
            third.rename(third.with_name(third.name + "-moved"))
            third.symlink_to(outside, target_is_directory=True)
            swapped.append(True)
        return real_parse(*args)

    monkeypatch.setattr(inventory, "parse", swaps_after_the_check)
    try:
        copy = backup.copy_file_store(tmp_path / "store", tmp_path / "files", refs)
    except (backup.Refused, backup.BackupError):
        copy = None
    assert swapped, "the hook never ran; the test is not exercising the race"
    assert copy is None or not any(m.endswith("stolen.key") for m in copy.members)
    for path in (tmp_path / "files").rglob("*"):
        if path.is_file():
            assert leak_canary not in path.read_text(errors="replace"), path


@pytest.mark.spec("req-tap-backup-file-store-1")
def test_a_file_held_through_the_grid_is_found_and_resolved(
    transactional_db: Any, tmp_path: Path, settings: Any
) -> None:
    """PR #2140 round 2: a real file node, written through the holding service and committed, is read by
    the files-only database read and resolves to its object; it is not listed as after_snapshot."""
    import io

    from tap_files.holding import hold_file
    from tap_files.store.layout import urn
    from tap_files.store.local import LocalBackend

    root = tmp_path / "store"
    root.mkdir()
    LocalBackend(root).initialise()
    settings.TAP_FILES_ROOT = str(root)
    held = hold_file("/reports/held.txt", io.BytesIO(b"held through the grid"))
    facts = backup.read_database(_test_database_url())
    identifier = urn(str(held.entity_id))
    assert {r["entity_id"] for r in facts.file_refs} >= {str(held.entity_id)}
    mine = [r for r in facts.file_refs if r["entity_id"] == str(held.entity_id)]
    copy = backup.copy_file_store(root, tmp_path / "files", mine)
    assert copy.referenced == 1 and identifier not in copy.after_snapshot and copy.objects == 1


@pytest.mark.spec("req-tap-backup-file-store-3")
def test_a_store_that_cannot_be_read_refuses_rather_than_reading_as_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR #2140 round 3: a store root the backup cannot stat (EACCES) is an error, never none-exists, even
    with no file references, or its unreferenced objects would be dropped and the archive sealed."""
    import errno

    _live_store(tmp_path / "store", b"body")
    real_stat = os.stat

    def denied(path: Any, *args: Any, **kwargs: Any) -> Any:
        if str(path) == "ocfl" or str(path).endswith("/ocfl"):
            raise PermissionError(errno.EACCES, "Permission denied", str(path))
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", denied)
    with pytest.raises(backup.BackupError, match=r"ocfl cannot be read \(PermissionError"):
        backup.copy_file_store(tmp_path / "store", tmp_path / "files", [])


@pytest.mark.parametrize(
    ("where", "make_dir"),
    [("stray-export.csv", False), ("exports", True), ("extensions/notes.txt", False)],
)
def test_a_stray_entry_at_the_storage_root_refuses(tmp_path: Path, where: str, make_dir: bool) -> None:
    """PR #2140 round 3: the storage root may hold only what the store writes there and its hash-tuple
    directories; anything else would leave unscanned, so it refuses, naming the entry."""
    import re

    live, refs = _live_store(tmp_path / "store", b"body")
    stray = live.ocfl / where
    if make_dir:
        stray.mkdir()
        (stray / "dump.sql").write_text("not an object")
    else:
        stray.write_text("not an object")
    with pytest.raises(backup.Refused, match=rf"files/ocfl/{re.escape(where)} is not part of the storage root"):
        backup.copy_file_store(tmp_path / "store", tmp_path / "files", refs)


def test_the_declared_storage_root_is_what_the_store_writes(tmp_path: Path) -> None:
    """The allowed set is exactly what initialise() writes: no OCFL specification text, nothing else."""
    from tap_files.store.local import LocalBackend

    root = tmp_path / "store"
    root.mkdir()
    LocalBackend(root).initialise()
    written = {p.relative_to(root / "ocfl").as_posix() for p in (root / "ocfl").rglob("*") if p.is_file()}

    def flatten(tree: dict[str, Any], prefix: str = "") -> dict[str, bytes]:
        out: dict[str, bytes] = {}
        for name, sub in tree.items():
            out |= {prefix + name: sub} if isinstance(sub, bytes) else flatten(sub, f"{prefix}{name}/")
        return out

    declared = flatten(backup._declared_storage_root())
    assert set(declared) == written
    for rel, body in declared.items():
        assert (root / "ocfl" / rel).read_bytes() == body, rel


@pytest.mark.parametrize("name", ["0=ocfl_1.1", "ocfl_layout.json", "extensions/0003-hash-and-id-n-tuple-storage-layout/config.json"])
def test_a_storage_root_file_that_differs_from_what_the_store_writes_refuses(tmp_path: Path, name: str) -> None:
    """tap#2143: the storage root's own files are not otherwise scanned, so each must hold exactly the bytes
    the store writes there; a key appended to one refuses, naming it, and nothing of it is copied."""
    live, refs = _live_store(tmp_path / "store", b"body")
    target = live.ocfl / name
    target.chmod(0o644)
    leak_canary = "appended-key-" + "Q" * 16
    target.write_bytes(target.read_bytes() + leak_canary.encode())
    with pytest.raises(backup.Refused, match=rf"files/ocfl/{name} does not hold what the store writes there"):
        backup.copy_file_store(tmp_path / "store", tmp_path / "files", refs)
    for path in (tmp_path / "files").rglob("*"):
        if path.is_file():
            assert leak_canary not in path.read_text(errors="replace"), path


@pytest.mark.parametrize("with_store", [False, True])
def test_a_store_root_that_is_a_link_refuses_even_with_no_storage_root(tmp_path: Path, with_store: bool) -> None:
    """tap#2143: the no-link rule starts at the configured root itself, so a root that is a link refuses
    before ocfl/ is looked for; with nothing behind it, it is not read as none-exists."""
    real = tmp_path / "real"
    if with_store:
        _live_store(real, b"body")
    else:
        real.mkdir()
    linked = tmp_path / "store"
    linked.symlink_to(real, target_is_directory=True)
    with pytest.raises(backup.Refused, match="the store root .* is not a real directory"):
        backup.copy_file_store(linked, tmp_path / "files", [])


@pytest.mark.parametrize("name", ["0=ocfl_1.1", "ocfl_layout.json", "extensions/0003-hash-and-id-n-tuple-storage-layout/config.json"])
def test_a_missing_storage_root_file_refuses(tmp_path: Path, name: str) -> None:
    """PR #2148 round 1: every file the store writes at its storage root must be present, even in a store
    with no objects; a copy without one could not be reopened, so it refuses, naming the file."""
    from tap_files.store.local import LocalBackend

    root = tmp_path / "store"
    root.mkdir()
    LocalBackend(root).initialise()
    (root / "ocfl" / name).unlink()
    with pytest.raises(backup.Refused, match=rf"files/ocfl/{name} is missing"):
        backup.copy_file_store(root, tmp_path / "files", [])


def test_initialise_never_adopts_a_directory_that_appears_during_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR #2148 round 1: initialise creates each storage-root directory itself; one that appears after the
    empty-root check (here, the layout extension's directory) fails it rather than being written through."""
    from tap_files.store import local
    from tap_files.store.layout import LAYOUT_EXTENSION

    root = tmp_path / "store"
    root.mkdir()
    real_write = local._write_new
    planted: list[bool] = []

    def plants_the_directory(path: Path, *args: Any, **kwargs: Any) -> None:
        if not planted:
            (root / "ocfl" / "extensions" / LAYOUT_EXTENSION).mkdir(parents=True)
            planted.append(True)
        real_write(path, *args, **kwargs)

    monkeypatch.setattr(local, "_write_new", plants_the_directory)
    with pytest.raises(FileExistsError):
        local.LocalBackend(root).initialise()
    assert planted


def test_objects_are_listed_from_the_opened_root_not_the_configured_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """tap#2150: after ocfl/ is opened, the configured root path is swapped for another valid store that holds
    only the referenced object. The objects are listed from the opened directory, so the unreferenced object
    of the opened store is still copied. When the listing walked the path again, it was left out silently."""
    import shutil as sh

    from tap_files.store.layout import object_path, urn

    root = tmp_path / "store"
    live, refs = _live_store(root, b"referenced", b"unreferenced")
    other = tmp_path / "other"
    sh.copytree(root, other, symlinks=True)
    sh.rmtree(other / "ocfl" / object_path(urn(refs[1]["entity_id"])))
    real_declared = backup._declared_storage_root
    swapped: list[bool] = []

    def swaps_the_root_path() -> Any:
        """Hooked just after ocfl/ is opened, before objects are listed."""
        if not swapped:
            root.rename(tmp_path / "store-opened")
            other.rename(root)
            swapped.append(True)
        return real_declared()

    monkeypatch.setattr(backup, "_declared_storage_root", swaps_the_root_path)
    copy = backup.copy_file_store(root, tmp_path / "files", refs[:1])
    assert swapped
    assert copy.objects == 2 and copy.after_snapshot == [urn(refs[1]["entity_id"])]


def test_the_storage_root_is_listed_once_and_the_walk_takes_only_what_was_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """tap#2150 round 1: the opened ``ocfl/`` is listed once. An entry that appears after that listing is not
    walked unchecked by a second listing; the walk takes the hash-tuple names the root check passed."""
    live, refs = _live_store(tmp_path / "store", b"body")
    ocfl = (tmp_path / "store" / "ocfl").stat()
    real_listdir = os.listdir
    listings: list[int] = []

    def listdir(path: Any = ".") -> list[str]:
        names = real_listdir(path)
        if isinstance(path, int):
            st = os.fstat(path)
            if (st.st_dev, st.st_ino) == (ocfl.st_dev, ocfl.st_ino):
                listings.append(path)
                if len(listings) == 1:
                    (tmp_path / "store" / "ocfl" / "zz-appeared").mkdir()
        return names

    monkeypatch.setattr(os, "listdir", listdir)
    copy = backup.copy_file_store(tmp_path / "store", tmp_path / "files", refs)
    assert len(listings) == 1
    assert copy.objects == 1
    assert not [m for m in copy.members if "zz-appeared" in m]


@pytest.mark.parametrize("stray", ["not-a-tuple", "object-without-marker", "misplaced-object", "not-a-urn"])
def test_a_stray_below_the_storage_root_refuses(tmp_path: Path, stray: str) -> None:
    """tap#2150: what lies under the hash-tuple directories is walked, not passed over: a non-tuple directory,
    a directory without an object marker, an object outside its layout path, or an object directory not named
    for a urn:uuid refuses, naming it. Each case requires its own refusal, so none can pass on another's."""
    from tap_files.store import inventory as inv
    from tap_files.store.layout import object_path, urn

    live, refs = _live_store(tmp_path / "store", b"body")
    objdir = live.ocfl / object_path(urn(refs[0]["entity_id"]))
    if stray == "not-a-tuple":
        (objdir.parents[1] / "zz-not-hex").mkdir()
        expected = "is not a hash-tuple directory"
    elif stray == "object-without-marker":
        (objdir.parent / "urn%3auuid%3a00000000-0000-4000-8000-000000000000").mkdir()
        expected = "holds no object marker"
    elif stray == "misplaced-object":
        # The same, valid object name, moved into another valid tuple directory: only the layout check catches it.
        other = objdir.parents[1] / ("000" if objdir.parent.name != "000" else "fff")
        other.mkdir(exist_ok=True)
        objdir.rename(other / objdir.name)
        expected = "is not where the store's layout puts"
    else:
        named = objdir.parent / "not-a-urn"
        named.mkdir()
        (named / inv.OBJECT_MARKER).write_text("ocfl_object_1.1\n")
        expected = "is not named for a urn:uuid"
    with pytest.raises(backup.Refused, match=expected):
        backup.copy_file_store(tmp_path / "store", tmp_path / "files", [])


# --- plugin data (req-tap-backup-plugin-data, owner rulings Q398a-e) --------------------------------

_PLUGIN_ONLY_FILES = ["--only", "files", "--skip", "file-store", "--skip", "local-plugins"]


def _plugin_dir(root: Path, slug: str, durability: str, consistent_copy: dict[str, Any] | None = None) -> Path:
    """A provisioned plugin data directory, its description file as core writes it."""
    path = root / slug
    path.mkdir(parents=True, mode=0o700)
    doc: dict[str, Any] = {
        "format_version": 1, "slug": slug, "durability": durability, "purpose": "test data", "max_bytes": 1 << 20,
        "executes": False, "location": "volume", "created_by_plugin_version": "1.0.0",
        "created_at": "2026-12-28T00:00:00Z",
    }  # fmt: skip
    if consistent_copy is not None:
        doc["consistent_copy"] = consistent_copy
    (path / ".tap-plugin-dir.json").write_text(json.dumps(doc))
    if durability == "cache":
        (path / "CACHEDIR.TAG").write_bytes(b"Signature: 8a477f597d28d172789f06886806bc55\n")
    return path


def _wal_database(path: Path) -> sqlite3.Connection:
    """A WAL-mode database with committed rows still only in its -wal file; the connection holds it so."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA wal_autocheckpoint=0")
    conn.execute("CREATE TABLE t (v TEXT)")
    conn.executemany("INSERT INTO t VALUES (?)", [(f"row{i}",) for i in range(50)])
    return conn


def _plugin_volume(root: Path) -> tuple[Path, sqlite3.Connection]:
    """A volume with one state plugin declaring a sqlite copy, one cache plugin, and core's scratch."""
    volume = root / "plugin-data"
    alpha = _plugin_dir(volume, "alpha", "state", {"method": "sqlite", "files": ["stores/*.sqlite"]})
    conn = _wal_database(alpha / "stores" / "one.sqlite")
    (alpha / "settings.json").write_text('{"refresh": "hourly"}\n')
    (alpha / "clones" / "repo").mkdir(parents=True)
    (alpha / "clones" / "repo" / "README").write_text("dataset\n")
    (alpha / ".tap-staging").mkdir()
    (alpha / ".tap-staging" / "half-written").write_text("x")
    beta = _plugin_dir(volume, "beta", "cache")
    (beta / "blob").write_text("rebuildable\n")
    (volume / ".tap-runs").mkdir()
    (volume / ".tap-runs" / "scratch").write_text("x")
    return volume, conn


def _create_plugin_data(root: Path, environ: dict[str, str], monkeypatch: pytest.MonkeyPatch, *extra: str) -> Path:
    monkeypatch.setattr(backup, "LOGS_DIR", root / "logs")
    monkeypatch.setenv("TAP_SECRETS_ROOT", environ["TAP_SECRETS_ROOT"])
    args = backup.build_parser().parse_args(
        ["create", *DECLARED, *_PLUGIN_ONLY_FILES, "--output", str(root / "out"), *extra]
    )
    return backup.create(backup.plan_create(args, environ), environ, ["test"], print_=lambda _l: None)


@pytest.mark.spec("req-tap-backup-plugin-data-1")
@pytest.mark.spec("req-tap-backup-plugin-data-3")
def test_state_is_taken_consistently_and_caches_are_left_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Live mode: the declared database is a consistent copy holding rows still in its WAL, the rest of the
    state directory is copied plain and marked so, the cache is omitted by default, and core's scratch stays."""
    volume, conn = _plugin_volume(tmp_path)
    try:
        environ = {**_scene(tmp_path), "TAP_PLUGIN_DATA_ROOT": str(volume)}
        archive = _create_plugin_data(tmp_path, environ, monkeypatch)
    finally:
        conn.close()
    members = _members(archive)
    manifest = json.loads(members[backup.MANIFEST])
    backup.validate_manifest(manifest)
    prefix = "plugin-data/alpha/state"
    entry = manifest["contents"]["plugin-data"]
    assert entry["state"] == "included" and entry["scanned"] == "names-only"
    assert sorted(entry["members"]) == sorted([
        f"{prefix}/.tap-plugin-dir.json", f"{prefix}/clones/repo/README", f"{prefix}/settings.json",
        f"{prefix}/stores/one.sqlite",
    ])  # fmt: skip
    assert entry["plugins"] == {"alpha": {
        "consistent_copy": "sqlite", "copied_by_method": [f"{prefix}/stores/one.sqlite"],
        "plain_files_copied": "while serving",
    }}  # fmt: skip
    assert manifest["contents"]["plugin-caches"] == {
        "state": "omitted", "by": "default", "note": "cache directories are left out by default: beta",
    }  # fmt: skip
    assert not [m for m in members if "beta" in m or ".tap-runs" in m or ".tap-staging" in m or m.endswith("-wal")]
    copy = tmp_path / "copy.sqlite"
    copy.write_bytes(members[f"{prefix}/stores/one.sqlite"])
    check = sqlite3.connect(copy)
    try:
        assert check.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert check.execute("SELECT count(*) FROM t").fetchone() == (50,)
    finally:
        check.close()
    assert backup.verify(archive, expected_digest=None).database_included is False


@pytest.mark.spec("req-tap-backup-plugin-data-2")
def test_live_mode_refuses_a_state_directory_without_a_consistent_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Named, every one at once, before the output directory exists."""
    volume = tmp_path / "plugin-data"
    for slug in ("gamma", "delta"):
        (_plugin_dir(volume, slug, "state") / "data.bin").write_text("state\n")
    _plugin_dir(volume, "beta", "cache")
    environ = {**_scene(tmp_path), "TAP_PLUGIN_DATA_ROOT": str(volume)}
    with pytest.raises(backup.Refused, match=r"plugin data: delta, gamma keep a state directory .* --mode maintenance"):
        _create_plugin_data(tmp_path, environ, monkeypatch)
    assert not (tmp_path / "out").exists()


def test_maintenance_mode_copies_every_file_plain(tmp_path: Path) -> None:
    """With the services stopped nothing writes, so the database and its WAL are taken as files."""
    volume, conn = _plugin_volume(tmp_path)
    try:
        survey = backup.survey_plugin_data(volume, "maintenance")
        copy = backup.copy_plugin_data(survey, tmp_path / "staging" / "plugin-data", "maintenance")
    finally:
        conn.close()
    assert "plugin-data/alpha/state/stores/one.sqlite-wal" in copy.members
    assert copy.plugins["alpha"] == {
        "consistent_copy": "sqlite", "copied_by_method": [], "plain_files_copied": "services stopped",
    }  # fmt: skip
    assert survey.caches == ["beta"]


def test_no_volume_means_plugin_data_none_exists(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    environ = _scene(tmp_path)
    archive = _create_plugin_data(tmp_path, environ, monkeypatch)
    contents = json.loads(_members(archive)[backup.MANIFEST])["contents"]
    assert contents["plugin-data"] == {"state": "none-exists"}
    assert contents["plugin-caches"] == {"state": "none-exists"}


@pytest.mark.spec("req-tap-backup-secrets-9")
def test_plugin_data_is_checked_by_name_not_content(tmp_path: Path) -> None:
    """A dataset quoting a credential shape is taken; a secret-store file name refuses, naming it (Q398d)."""
    volume = tmp_path / "plugin-data"
    alpha = _plugin_dir(volume, "alpha", "state")
    # Assembled at run time so the test file itself holds no credential shape; the scanner flags the result.
    quoted = "AKIA" + "IOSFODNN7" + "EXAMPLE"
    assert scan_text(f"key: {quoted}\n", path="advisory.txt")
    (alpha / "advisory.txt").write_text(f"example key from an advisory: {quoted}\n")
    survey = backup.survey_plugin_data(volume, "maintenance")
    copy = backup.copy_plugin_data(survey, tmp_path / "a" / "plugin-data", "maintenance")
    assert "plugin-data/alpha/state/advisory.txt" in copy.members
    (alpha / "nested").mkdir()
    (alpha / "nested" / "cloud.secret.json").write_text("{}")
    with pytest.raises(
        backup.BackupError,
        match=r"plugin data: plugin-data/alpha/state/nested/cloud.secret.json has a secret-store file name",
    ):
        backup.copy_plugin_data(survey, tmp_path / "b" / "plugin-data", "maintenance")


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("no-description", "is missing; without it nothing says"),
        ("bad-description", "does not match its schema"),
        ("other-slug", "names another slug"),
        ("stray-root-entry", "is not named for a plugin slug"),
        ("linked-directory", "is not a real directory"),
        ("link-inside", "is a link; the backup takes no link"),
    ],
)
def test_what_the_volume_cannot_say_refuses(tmp_path: Path, case: str, expected: str) -> None:
    volume = tmp_path / "plugin-data"
    alpha = _plugin_dir(volume, "alpha", "state")
    if case == "no-description":
        (alpha / ".tap-plugin-dir.json").unlink()
    elif case == "bad-description":
        (alpha / ".tap-plugin-dir.json").write_text(json.dumps({"format_version": 1, "slug": "alpha"}))
    elif case == "other-slug":
        doc = json.loads((alpha / ".tap-plugin-dir.json").read_text())
        (alpha / ".tap-plugin-dir.json").write_text(json.dumps({**doc, "slug": "omega"}))
    elif case == "stray-root-entry":
        (volume / "Not-A-Slug").mkdir()
    elif case == "linked-directory":
        (volume / "linked").symlink_to(alpha)
    else:
        (alpha / "elsewhere").symlink_to(tmp_path)
    with pytest.raises(backup.Refused, match=expected):
        survey = backup.survey_plugin_data(volume, "maintenance")
        backup.copy_plugin_data(survey, tmp_path / "out" / "plugin-data", "maintenance")


def test_lost_and_found_and_core_names_at_the_root_are_not_taken(tmp_path: Path) -> None:
    volume = tmp_path / "plugin-data"
    _plugin_dir(volume, "alpha", "state")
    (volume / "lost+found").mkdir()
    (volume / ".tap-probe-1").write_text("")
    survey = backup.survey_plugin_data(volume, "maintenance")
    assert [d.slug for d in survey.directories] == ["alpha"]


def test_include_caches_stays_refused_until_a_consumer_needs_it() -> None:
    assert "--include-caches is not built" in _refusal(["create", *DECLARED, "--only", "db", "--include-caches"])


@pytest.mark.parametrize(
    ("table", "said"),
    [
        ({"method": "sqlite", "files": ["db.sqlite"]}, None),
        ({"method": "sqlite", "files": ["stores/*.sqlite", "x/[ab]?.db"]}, None),
        ({"method": "rsync", "files": ["db.sqlite"]}, "method must be one of"),
        ({"method": "sqlite"}, "files is required"),
        ({"method": "sqlite", "files": []}, "non-empty list"),
        ({"method": "sqlite", "files": ["../escape.db"]}, "relative path inside the directory"),
        ({"method": "sqlite", "files": ["/abs.db"]}, "relative path inside the directory"),
        ({"method": "sqlite", "files": ["**/x.db"]}, "uses '**'"),
        ({"method": "sqlite", "files": [".tap-plugin-dir.json"]}, "names a file core reserves"),
        ({"method": "sqlite", "files": ["db.sqlite"], "extra": 1}, "unknown keys"),
    ],
)
def test_the_consistent_copy_declaration_is_strict(tmp_path: Path, table: dict[str, Any], said: str | None) -> None:
    from tap_plugins.manifest import PluginManifestError, _parse_data_directory

    raw = {"purpose": "p", "durability": "state", "max_bytes": 1, "consistent_copy": table}
    if said is None:
        parsed = _parse_data_directory(raw, tmp_path / "tap-plugin.toml")
        assert parsed is not None and parsed.consistent_copy is not None
        assert parsed.consistent_copy.files == tuple(table["files"])
    else:
        with pytest.raises(PluginManifestError, match=re.escape(said)):
            _parse_data_directory(raw, tmp_path / "tap-plugin.toml")


def test_a_cache_directory_declares_no_consistent_copy(tmp_path: Path) -> None:
    from tap_plugins.manifest import PluginManifestError, _parse_data_directory

    raw = {"purpose": "p", "durability": "cache", "max_bytes": 1,
           "consistent_copy": {"method": "sqlite", "files": ["db.sqlite"]}}  # fmt: skip
    with pytest.raises(PluginManifestError, match="only for a 'state' directory"):
        _parse_data_directory(raw, tmp_path / "tap-plugin.toml")


def test_a_database_replaced_after_it_is_checked_refuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The entry is swapped for another database after the backup opened and checked it: SQLite, which opens
    by name, must not copy the newcomer under the checked file's member."""
    volume = tmp_path / "plugin-data"
    alpha = _plugin_dir(volume, "alpha", "state", {"method": "sqlite", "files": ["db.sqlite"]})
    for name in ("db.sqlite", "other.sqlite"):
        conn = sqlite3.connect(alpha / name)
        conn.execute("CREATE TABLE t (v TEXT)")
        conn.commit()
        conn.close()
    real_open = backup._open_file_at

    def open_then_swap(dir_fd: int, name: str, member: str) -> Any:
        handle = real_open(dir_fd, name, member)
        if name == "db.sqlite":
            # The checked file moves aside, still linked, and another takes its name.
            os.rename(alpha / "db.sqlite", alpha / "db.old")
            os.rename(alpha / "other.sqlite", alpha / "db.sqlite")
        return handle

    monkeypatch.setattr(backup, "_open_file_at", open_then_swap)
    survey = backup.survey_plugin_data(volume, "live")
    with pytest.raises(
        backup.BackupError, match=r"plugin data: plugin-data/alpha/state/db\.sqlite was replaced while it was copied"
    ):
        backup.copy_plugin_data(survey, tmp_path / "out" / "plugin-data", "live")
    assert not (tmp_path / "out" / "plugin-data" / "alpha" / "state" / "db.sqlite").exists()


def _sqlite_file(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE t (v TEXT)")
    conn.commit()
    conn.close()


@pytest.mark.spec("req-tap-backup-secrets-9")
def test_a_declared_database_with_a_secret_store_name_refuses(tmp_path: Path) -> None:
    """PR #2171 round 1: the name check runs before either copier, so a pattern cannot carry a
    secret-store file past it."""
    volume = tmp_path / "plugin-data"
    alpha = _plugin_dir(volume, "alpha", "state", {"method": "sqlite", "files": ["*"]})
    _sqlite_file(alpha / "cloud.secret.json")
    survey = backup.survey_plugin_data(volume, "live")
    with pytest.raises(
        backup.BackupError, match=r"plugin-data/alpha/state/cloud\.secret\.json has a secret-store file name"
    ):
        backup.copy_plugin_data(survey, tmp_path / "out" / "plugin-data", "live")


@pytest.mark.spec("req-tap-backup-plugin-data-3")
def test_a_copy_that_fails_the_integrity_check_refuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PR #2171 round 1: the staged copy is checked before it is accepted; a verdict other than ok refuses."""
    volume = tmp_path / "plugin-data"
    alpha = _plugin_dir(volume, "alpha", "state", {"method": "sqlite", "files": ["db.sqlite"]})
    _sqlite_file(alpha / "db.sqlite")
    checked: list[str] = []
    real = backup._sqlite_integrity

    def says_corrupt(conn: Any) -> str:
        checked.append(real(conn))
        return "*** in database main *** Page 2: btreeInitPage() returns error code 11"

    monkeypatch.setattr(backup, "_sqlite_integrity", says_corrupt)
    survey = backup.survey_plugin_data(volume, "live")
    with pytest.raises(
        backup.BackupError, match=r"the copy of plugin-data/alpha/state/db\.sqlite fails SQLite's integrity check"
    ):
        backup.copy_plugin_data(survey, tmp_path / "out" / "plugin-data", "live")
    assert checked == ["ok"]
    assert not (tmp_path / "out" / "plugin-data" / "alpha" / "state" / "db.sqlite").exists()


def test_a_wildcard_takes_only_regular_files_and_never_the_description_file(tmp_path: Path) -> None:
    """PR #2171 round 1: a root ``*`` matches the databases, not the description file; ``stores/*`` matching a
    directory walks it."""
    volume = tmp_path / "plugin-data"
    alpha = _plugin_dir(volume, "alpha", "state", {"method": "sqlite", "files": ["*.db", "*", "stores/*"]})
    _sqlite_file(alpha / "top.db")
    _sqlite_file(alpha / "stores" / "one.sqlite")
    (alpha / "stores" / "nested").mkdir()
    (alpha / "stores" / "nested" / "notes.txt").write_text("kept\n")
    survey = backup.survey_plugin_data(volume, "live")
    copy = backup.copy_plugin_data(survey, tmp_path / "out" / "plugin-data", "live")
    prefix = "plugin-data/alpha/state"
    assert sorted(copy.plugins["alpha"]["copied_by_method"]) == [f"{prefix}/stores/one.sqlite", f"{prefix}/top.db"]
    assert f"{prefix}/.tap-plugin-dir.json" in copy.members
    assert f"{prefix}/stores/nested/notes.txt" in copy.members
    description = tmp_path / "out" / "plugin-data" / "alpha" / "state" / ".tap-plugin-dir.json"
    assert json.loads(description.read_text())["slug"] == "alpha"
