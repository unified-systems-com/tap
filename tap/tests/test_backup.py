"""The full backup: ``create``, ``verify`` and ``restore`` (specs/spec-tap-backup.md, owner ruling Q411).

One archive is taken per module from the test run's own database and two small volumes, and read by
many tests; the tests that need a failure, a refusal or a crafted archive build their own.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import secrets
import subprocess
import sys
import tarfile
import time
import uuid
from collections.abc import Iterator
from compression import zstd
from pathlib import Path
from typing import Any
from unittest import mock
from urllib.parse import urlsplit, urlunsplit

import pytest
from django.db import connection

from tap import backup, backup_crypto, env_registry, installation_identity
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
        "TAP_BACKUP_SERVICES_STOPPED_AT": "2026-12-28T00:00:00Z",
        "TAP_BACKUP_IMAGE_WEB": "sha256:web-image",
        "TAP_BACKUP_IMAGE_DB": "sha256:db-image",
        "PATH": os.environ.get("PATH", ""),
    }
    environ.update(extra)
    return environ


DECLARED = ["--reason", "backup test", "--secrets", "exclude", "--no-encrypt"]
#: A passphrase long enough for the rule (owner ruling Q414b), assembled so no literal looks like one.
PASSPHRASE = "-".join(["correct", "horse", "battery", "staple"])


def _create(
    tmp_path: Path,
    *extra: str,
    environ: dict[str, str] | None = None,
    declared: list[str] | None = None,
    passphrase: str | None = None,
    **kw: Any,
) -> Path:
    argv = ["create", *(DECLARED if declared is None else declared), "--output", str(tmp_path), *extra]
    args = backup.build_parser().parse_args(argv)
    environ = environ or _environ()
    key = None if passphrase is None else backup_crypto.check_passphrase(passphrase)
    plan = backup.plan_create(args, environ)
    return backup.create(plan, environ, ["test"], passphrase=key, print_=lambda _l: None, **kw)


def _volumes(root: Path) -> dict[str, str]:
    """A small file store and plugin data volume, with a link and a lost+found, as the environment names them."""
    files, plugins = root / "files", root / "plugin-data"
    (files / "objects" / "ab").mkdir(parents=True)
    (files / "objects" / "ab" / "v1").write_bytes(b"stored bytes\n")
    (files / "lost+found").mkdir()
    (plugins / "alpha" / "state").mkdir(parents=True)
    (plugins / "alpha" / "state" / "db.sqlite").write_bytes(b"plugin state\n")
    (plugins / "alpha" / "state" / "current").symlink_to("db.sqlite")
    return {"TAP_FILES_ROOT": str(files), "TAP_PLUGIN_DATA_ROOT": str(plugins)}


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
        args = backup.build_parser().parse_args(["create", *DECLARED, "--output", str(out)])
        environ = _environ(**_volumes(tmp_path_factory.mktemp("volumes")))
        plan = backup.plan_create(args, environ)
        archive = backup.create(plan, environ, ["test"], passphrase=None, print_=printed.append)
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
@pytest.mark.spec("req-tap-backup-manifest-2")
def test_every_missing_declaration_is_named_at_once(capsys: pytest.CaptureFixture[str]) -> None:
    status = backup.main(["create"], {"DATABASE_URL": "postgresql://u:p@unreachable.invalid/x"})
    err = capsys.readouterr().err
    assert status == backup.EXIT_REFUSED
    for needed in ("--reason", "--secrets include|exclude", "--encrypt or --no-encrypt"):
        assert needed in err
    assert "connect" not in err


@pytest.mark.spec("req-tap-backup-manifest-2")
def test_a_blank_reason_is_missing() -> None:
    assert "--reason" in _refusal(["create", "--reason", "  ", *DECLARED[2:]])


@pytest.mark.spec("req-tap-backup-declarations-2")
def test_secrets_are_never_in_an_unencrypted_archive() -> None:
    message = _refusal(["create", "--reason", "r", "--secrets", "include", "--no-encrypt"])
    assert "--secrets include --no-encrypt is refused" in message and "Q416" in message


def test_encrypt_and_no_encrypt_are_one_choice() -> None:
    with pytest.raises(backup.Refused, match="not allowed with"):
        backup.build_parser().parse_args(["create", *DECLARED, "--encrypt"])


def test_passphrase_stdin_needs_encryption() -> None:
    assert "--no-encrypt asks for none" in _refusal(["create", *DECLARED, "--passphrase-stdin"])


@pytest.mark.parametrize(
    "gone",
    [["--mode", "live"], ["--only", "db"], ["--skip", "logs"], ["--secret-key", "exclude"], ["--no-password"],
     ["--include-caches"], ["--exclude-history"]],
)  # fmt: skip
def test_the_retired_options_are_gone(gone: list[str]) -> None:
    with pytest.raises(backup.Refused, match="unrecognized arguments"):
        backup.build_parser().parse_args(["create", *DECLARED, *gone])


@pytest.mark.spec("req-tap-backup-consistency-3")
def test_create_runs_only_under_the_wrapper(tmp_path: Path) -> None:
    with pytest.raises(backup.Refused, match="scripts/tap-backup"):
        backup.check_services_stopped({})
    assert backup.check_services_stopped({"TAP_BACKUP_SERVICES_STOPPED_AT": "2026-12-22T00:00:00Z"})
    environ = {k: v for k, v in _environ().items() if k != "TAP_BACKUP_SERVICES_STOPPED_AT"}
    with pytest.raises(backup.Refused, match="scripts/tap-backup"):
        _create(tmp_path, environ=environ)
    assert _left(tmp_path) == []


# --- the components -------------------------------------------------------------------------------


@pytest.mark.spec("req-tap-backup-manifest-3")
def test_every_component_has_one_state(taken: tuple[Path, list[str]], manifest: dict[str, Any]) -> None:
    names = set(_members(taken[0]))
    assert names == {backup.MANIFEST, backup.SUMS, backup.DUMP, backup.TOC, backup.PROFILE, backup.ENV_FILE,
                     backup.FILES_TAR, backup.PLUGIN_DATA_TAR}  # fmt: skip
    contents = manifest["contents"]
    assert list(contents) == sorted(backup.COMPONENTS) or set(contents) == set(backup.COMPONENTS)
    assert contents["db"] == {"state": "included", "members": [backup.DUMP, backup.TOC]}
    assert contents["file-store"] == {"state": "included", "members": [backup.FILES_TAR]}
    for name in backup.SECRET_COMPONENTS:
        assert contents[name] == {"state": "omitted", "by": "request", "note": "--secrets exclude"}
    assert contents["logs"] == {"state": "omitted", "by": "default", "note": backup.LOGS_NOTE}
    assert contents["dev-credentials"] == {"state": "omitted", "by": "default", "note": backup.DEV_CREDENTIALS_NOTE}
    assert manifest["form"] == "no-secrets" and manifest["encrypted"] is False


@pytest.mark.spec("req-tap-backup-manifest-3")
def test_an_unset_volume_is_none_exists(django_db_blocker: Any, tmp_path: Path) -> None:
    with django_db_blocker.unblock():
        archive = _create(tmp_path)
    contents = json.loads(_members(archive)[backup.MANIFEST])["contents"]
    assert contents["file-store"]["state"] == contents["plugin-data"]["state"] == "none-exists"
    assert "TAP_FILES_ROOT is not set" in contents["file-store"]["note"]


# --- the manifest ---------------------------------------------------------------------------------


@pytest.mark.spec("req-tap-backup-manifest-1")
@pytest.mark.spec("req-tap-backup-declarations-3")
def test_the_manifest_is_valid_and_records_every_declaration(manifest: dict[str, Any]) -> None:
    backup.validate_manifest(manifest)
    assert manifest["schema"] == backup.MANIFEST_SCHEMA_ID
    assert (manifest["form"], manifest["encrypted"]) == ("no-secrets", False)
    assert manifest["acquisition"]["reason"] == "backup test"
    assert manifest["acquisition"]["services_stopped_at"] == "2026-12-28T00:00:00Z"
    assert manifest["instance"]["grid_id"] == GRID_ID
    assert manifest["instance"]["images"] == {"web": "sha256:web-image", "db": "sha256:db-image"}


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
            [sys.executable, "-m", "tap.backup", "create", *DECLARED, "--output", str(tmp_path)],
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
    assert ".tap-backups/" in lines and ".tap-restore-secrets/" in lines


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
            args = backup.build_parser().parse_args(["create", *DECLARED, "--output", str(tmp_path / "out")])
            plan = backup.plan_create(args, environ)
            archive = backup.create(plan, environ, ["test"], passphrase=None, print_=printed.append)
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
    name = f"tap-backup-{GRID_ID}-20261222T000000Z-no-secrets"
    marked = tmp_path / f"{name}.staging"
    marked.mkdir()
    (marked / backup.STAGING_MARKER).write_text(name)
    (tmp_path / f"{name}.tar.zst.partial").write_bytes(b"x")
    other = f"tap-backup-{GRID_ID}-20261222T000001Z-no-secrets"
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
    assert report.anchored and (report.form, report.encrypted) == ("no-secrets", False)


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
    extra = _rewritten(taken[0], tmp_path / "extra.tar.zst", {"boot/derived/added.boot.json": b"x"})
    with pytest.raises(backup.BackupError, match="'boot/derived/added.boot.json' is in the archive but not listed"):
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
        pytest.param([_file("env/../../x", b"x")], "escapes", marks=pytest.mark.spec("req-tap-backup-safe-read-1")),
        pytest.param([_link("env/tap.env", tarfile.SYMTYPE)], "symbolic link", marks=pytest.mark.spec("req-tap-backup-safe-read-2")),
        pytest.param([_link("env/tap.env", tarfile.LNKTYPE)], "hard link", marks=pytest.mark.spec("req-tap-backup-safe-read-2")),
        pytest.param([_file("env/tap.env", b"1"), _file("env/tap.env", b"2")], "appears twice", marks=pytest.mark.spec("req-tap-backup-safe-read-3")),
        pytest.param([_file("stray.txt", b"x")], "outside the archive layout", marks=pytest.mark.spec("req-tap-backup-safe-read-4")),
        pytest.param([_file("logs/app.log", b"x")], "outside the archive layout", marks=pytest.mark.spec("req-tap-backup-safe-read-4")),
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
    assert re.search(r"^TAP_FILES_ROOT='/.+/files'$", wiring, re.M)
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
    environ = _environ(TAP_BACKUP_DIR="/backups")
    backup.check_environment(environ)
    env = backup.environment_member(environ)
    assert "TAP_BACKUP" not in env
    # The passphrase is never an environment variable (Q414): a host that still sets the old one is told.
    with pytest.raises(backup.Refused, match="TAP_BACKUP_PASSWORD"):
        backup.check_environment(_environ(TAP_BACKUP_PASSWORD="opens-the-archive"))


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
    name = f"tap-backup-{GRID_ID}-20261222T000000Z-no-secrets"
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
    name = f"tap-backup-{GRID_ID}-20261222T000000Z-no-secrets"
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
    name = f"tap-backup-{GRID_ID}-20261222T000000Z-no-secrets"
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
    clean = _repack(tmp_path / "clean.tar.zst", [_file("env/tap.env", b"1")])
    swapped = _repack(tmp_path / "swapped.tar.zst", [_file("env/secrets.env", b"2")])
    real = backup.open_archive
    opened: list[Path] = []

    def open_twice(archive: Path, *rest: Any) -> Any:
        opened.append(archive)
        return real(clean if len(opened) == 1 else swapped, *rest)

    monkeypatch.setattr(backup, "open_archive", open_twice)
    staging = tmp_path / "staging"
    staging.mkdir()
    with pytest.raises(backup.BackupError, match="changed while it was read"):
        backup.extract_checked(clean, staging)


@pytest.mark.spec("req-tap-backup-safe-read-1")
def test_the_second_pass_runs_every_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clean = _repack(tmp_path / "clean.tar.zst", [_file("env/tap.env", b"1")])
    hostile = _repack(tmp_path / "hostile.tar.zst", [_file("../escape", b"x")])
    real = backup.open_archive
    opened: list[Path] = []

    def open_twice(archive: Path, *rest: Any) -> Any:
        opened.append(archive)
        return real(clean if len(opened) == 1 else hostile, *rest)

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


@pytest.mark.parametrize("component", ["db", "boot-profile", "environment"])
def test_the_schema_requires_the_core(manifest: dict[str, Any], component: str) -> None:
    manifest["contents"][component] = {"state": "omitted", "by": "request", "note": "dropped"}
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
    run_extra: str = "",
    secrets_bind: Path | None = None,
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
    volumes = [{"type": "bind", "source": str(secrets_bind), "target": "/run/tap-secrets"}] if secrets_bind else []
    config = json.dumps(
        {"name": project, "services": {"db": {"image": "tap-db:test"}, "web": {"image": "tap-web:test", "volumes": volumes}}}
    )
    fake = f"""#!/usr/bin/env bash
echo "$*" >> {calls}
case "$1 $2" in
  "ps --services") {services_cmd} ;;
  "ps -a") echo "cid-$4" ;;
  "config --format") echo '{config}' ;;
  "run "*) {wait}{run_extra}printf '%s\\n' {json.dumps(run_output)}; exit {run_status} ;;
esac
"""
    (root / "scripts" / "dc").write_text(fake)
    (root / "scripts" / "dc").chmod(0o755)
    (root / "bin").mkdir()
    (root / "bin" / "docker").write_text(f"""#!/usr/bin/env bash
echo "docker $*" >> {calls}
case "$1 $2" in
  "image inspect") [ "$5" = tap-web:test ] && echo sha256:web-image ;;
  "inspect --format") if [ "{running_image}" = FAIL ]; then exit 1; fi; case "$4" in cid-web) echo {running_image} ;; cid-db) echo sha256:db-image ;; esac ;;
esac
""")
    (root / "bin" / "docker").chmod(0o755)
    return wrapper, calls


def _run_wrapper(wrapper: Path, out: Path, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    argv = [str(wrapper), "--output", str(out), "create", "--"]
    env = {**os.environ, "PATH": f"{wrapper.parent.parent / 'bin'}:{os.environ['PATH']}"}
    return subprocess.run(argv, capture_output=True, text=True, check=False, env=env, input=stdin)  # nosec B603  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit — the wrapper under test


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
    line = f"archive: /tap-backups/tap-backup-{GRID_ID}-20261222T000000Z-no-secrets.tar.zst"
    wrapper, calls = _wrapper(tmp_path, services="web db", run_output=line, run_status=3)
    done = _run_wrapper(wrapper, tmp_path / "out")
    assert done.returncode == 3
    assert not list(tmp_path.rglob("*.maintenance.json"))
    assert "start web" in calls.read_text().splitlines()


@pytest.mark.spec("req-tap-backup-consistency-4")
def test_a_good_capture_writes_its_maintenance_report(tmp_path: Path) -> None:
    name = f"tap-backup-{GRID_ID}-20261222T000000Z-no-secrets.tar.zst"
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
    name = f"tap-backup-{GRID_ID}-20261222T000000Z-no-secrets.tar.zst"
    wrapper, calls = _wrapper(tmp_path, services="web db", run_output=f"archive: /tap-backups/{name}", hold=hold)
    argv = [str(wrapper), "--output", str(tmp_path / "one"), "create", "--"]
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
    name = f"tap-backup-{GRID_ID}-20261222T000000Z-no-secrets"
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
    """The file store marked absent while its tar is still in the archive: manifest and tar disagree."""
    members = _members(taken[0])
    manifest = json.loads(members[backup.MANIFEST])
    manifest["contents"]["file-store"] = {"state": "none-exists", "note": "said to be absent"}
    members[backup.MANIFEST] = (json.dumps(manifest) + "\n").encode()
    members[backup.SUMS] = "".join(
        f"{hashlib.sha256(body).hexdigest()}  {name}\n" for name, body in sorted(members.items()) if name != backup.SUMS
    ).encode()
    lying = _repack(tmp_path / "lying.tar.zst", [_file(n, b) for n, b in members.items()])
    with pytest.raises(backup.BackupError, match="component 'file-store' does not include it"):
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
    name = f"tap-backup-{GRID_ID}-20261222T000000Z-no-secrets"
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
def test_verify_refuses_a_tar_filed_under_another_component(taken: tuple[Path, list[str]], tmp_path: Path) -> None:
    """The file store's tar listed only under plugin data, with the file store absent."""
    members = _members(taken[0])
    manifest = json.loads(members[backup.MANIFEST])
    manifest["contents"]["file-store"] = {"state": "none-exists", "note": "said to be absent"}
    manifest["contents"]["plugin-data"] = {"state": "included", "members": [backup.PLUGIN_DATA_TAR, backup.FILES_TAR]}
    members[backup.MANIFEST] = (json.dumps(manifest) + "\n").encode()
    members[backup.SUMS] = "".join(
        f"{hashlib.sha256(body).hexdigest()}  {name}\n" for name, body in sorted(members.items()) if name != backup.SUMS
    ).encode()
    misfiled = _repack(tmp_path / "misfiled.tar.zst", [_file(n, b) for n, b in members.items()])
    with pytest.raises(backup.BackupError, match="component 'file-store' does not include it"):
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
        archive = _create(out)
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
    name = f"tap-backup-{GRID_ID}-20261222T000000Z-no-secrets"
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
    name = f"tap-backup-{GRID_ID}-20261222T000000Z-no-secrets"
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
    name = f"tap-backup-{GRID_ID}-20261222T000000Z-no-secrets"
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


# --- archive encryption (owner ruling Q414) -------------------------------------------------------

#: Iterations for tests of the format itself; every archive ``create`` writes uses ITERATIONS.
_FAST = 1000


def _seal(plain: bytes, passphrase: str = PASSPHRASE) -> bytes:
    raw = io.BytesIO()
    writer = backup_crypto.SealingWriter(raw, backup_crypto.check_passphrase(passphrase), iterations=_FAST)
    writer.write(plain)
    writer.close()
    return raw.getvalue()


def _unseal(sealed: bytes, passphrase: str = PASSPHRASE) -> bytes:
    """Open a stream sealed at ``_FAST``: the reader accepts only the count it is told this version writes."""
    keys = backup_crypto.KeyCache(backup_crypto.check_passphrase(passphrase))
    with mock.patch.object(backup_crypto, "ITERATIONS", _FAST):
        return backup_crypto.OpeningReader(io.BytesIO(sealed), keys, "test").read()


def _header_size(sealed: bytes) -> int:
    start = len(backup_crypto.MAGIC)
    return start + 4 + int.from_bytes(sealed[start : start + 4], "big")


@pytest.fixture
def small_chunks(monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setattr(backup_crypto, "CHUNK", 64)
    return 64


@pytest.mark.spec("req-tap-backup-encryption-1")
@pytest.mark.parametrize("size", [0, 1, 63, 64, 65, 128, 200])
def test_a_sealed_stream_opens_at_every_chunk_boundary(small_chunks: int, size: int) -> None:
    plain = secrets.token_bytes(size)
    sealed = _seal(plain)
    assert _unseal(sealed) == plain
    if size >= 16:  # a shorter random plaintext can turn up in the ciphertext by chance
        assert plain[:16] not in sealed[_header_size(sealed) :]


@pytest.mark.spec("req-tap-backup-encryption-2")
def test_the_header_names_every_parameter_and_the_defaults_are_the_rulings() -> None:
    assert (backup_crypto.KDF, backup_crypto.ITERATIONS) == ("pbkdf2-hmac-sha512", 600_000)
    assert (backup_crypto.CIPHER, backup_crypto.SALT_BYTES, backup_crypto.MIN_PASSPHRASE) == ("aes-256-gcm-stream", 16, 16)
    sealed = _seal(b"x")
    header = json.loads(sealed[len(backup_crypto.MAGIC) + 4 : _header_size(sealed)])
    assert header["kdf"]["name"] == "pbkdf2-hmac-sha512" and header["kdf"]["iterations"] == _FAST
    assert header["cipher"] == {**header["cipher"], "name": "aes-256-gcm-stream", "chunk": backup_crypto.CHUNK}
    assert _seal(b"x")[: _header_size(sealed)] != sealed[: _header_size(sealed)]  # a fresh salt every time


def _swap_chunks(sealed: bytes, size: int) -> bytes:
    head, body = sealed[: _header_size(sealed)], sealed[_header_size(sealed) :]
    step = size + backup_crypto.TAG
    return head + body[step : 2 * step] + body[:step] + body[2 * step :]


@pytest.mark.spec("req-tap-backup-encryption-3")
@pytest.mark.parametrize(
    "damage",
    [
        pytest.param(lambda s, n: s[:-1], id="last-byte-cut"),
        pytest.param(lambda s, n: s[: -(8 + backup_crypto.TAG)], id="last-chunk-dropped"),
        pytest.param(lambda s, n: s + b"more", id="bytes-appended"),
        pytest.param(lambda s, n: s[:-3] + bytes([s[-3] ^ 1]) + s[-2:], id="ciphertext-flipped"),
        pytest.param(_swap_chunks, id="chunks-reordered"),
        pytest.param(lambda s, n: s.replace(b'"iterations":1000', b'"iterations":1001'), id="header-changed"),
    ],
)
def test_a_changed_stream_never_opens(small_chunks: int, damage: Any) -> None:
    sealed = _seal(secrets.token_bytes(200))  # chunks of 64, 64, 64 and 8
    with pytest.raises(backup_crypto.EncryptionError):
        _unseal(damage(sealed, small_chunks))


def test_a_wrong_passphrase_never_opens() -> None:
    with pytest.raises(backup_crypto.EncryptionError, match="passphrase is wrong"):
        _unseal(_seal(b"secret bytes"), passphrase=PASSPHRASE + "!")


def test_a_header_naming_another_chunk_size_is_refused_before_reading_a_chunk(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backup_crypto, "CHUNK", 1 << 30)
    sealed = _seal(b"x")
    monkeypatch.undo()
    with pytest.raises(backup_crypto.EncryptionError, match="does not read"):
        _unseal(sealed)


@pytest.mark.spec("req-tap-backup-encryption-4")
def test_a_short_passphrase_is_refused_by_its_length_only() -> None:
    short = "fifteen-chars!!"
    with pytest.raises(backup_crypto.PassphraseRefused, match="is 15 characters; .* at least 16") as caught:
        backup_crypto.check_passphrase(short)
    assert short not in str(caught.value)


@pytest.mark.spec("req-tap-backup-encryption-4")
def test_the_passphrase_comes_from_standard_input_or_a_terminal_never_argv() -> None:
    assert backup_crypto.read_passphrase(from_stdin=True, confirm=True, stdin=io.StringIO(PASSPHRASE + "\nrest")) == (
        PASSPHRASE.encode()
    )
    with pytest.raises(backup_crypto.PassphraseRefused, match="--passphrase-stdin"):
        backup_crypto.read_passphrase(from_stdin=False, confirm=False, stdin=io.StringIO(PASSPHRASE))
    with pytest.raises(backup_crypto.PassphraseRefused, match="empty"):
        backup_crypto.read_passphrase(from_stdin=True, confirm=False, stdin=io.StringIO(""))
    import argparse

    commands = next(a for a in backup.build_parser()._actions if isinstance(a, argparse._SubParsersAction))
    for name in ("create", "verify", "restore"):
        options = {o for action in commands.choices[name]._actions for o in action.option_strings}
        assert {o for o in options if "passphrase" in o or "password" in o} == {"--passphrase-stdin"}, name


def test_one_passphrase_typed_two_ways_derives_one_key() -> None:
    assert backup_crypto.check_passphrase("e\u0301" * 16) == backup_crypto.check_passphrase("\u00e9" * 16)


@pytest.mark.spec("req-tap-backup-encryption-1")
@pytest.mark.spec("req-tap-backup-encryption-3")
def test_an_encrypted_archive_is_never_in_the_clear_and_verifies_with_its_passphrase(
    django_db_blocker: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    declared = ["--reason", "sealed", "--secrets", "exclude", "--encrypt"]
    with django_db_blocker.unblock():
        archive = _create(tmp_path / "out", declared=declared, passphrase=PASSPHRASE)
    assert archive.name.endswith(".tar.zst.tapenc") and backup_crypto.is_sealed(archive)
    raw = archive.read_bytes()
    assert b"tap.backup-manifest" not in raw and b"TAP_BASE_URL" not in raw
    assert Path(str(archive) + ".digest").exists()
    with pytest.raises(backup.Refused, match="is encrypted"):
        backup.verify(archive, expected_digest=None)
    with pytest.raises(backup.BackupError, match="passphrase is wrong"):
        backup.verify(archive, expected_digest=None, keys=backup_crypto.KeyCache(b"wrong-passphrase-of-length"))
    report = backup.verify(archive, expected_digest=None, keys=backup_crypto.KeyCache(PASSPHRASE.encode()))
    assert report.encrypted and report.form == "no-secrets"
    monkeypatch.setattr(sys, "stdin", io.StringIO(PASSPHRASE + "\n"))
    assert backup.main(["verify", str(archive), "--passphrase-stdin"], {}) == 0
    assert "encrypted" in capsys.readouterr().out


# --- the volumes ----------------------------------------------------------------------------------


def _tar_names(body: bytes) -> dict[str, tarfile.TarInfo]:
    with tarfile.open(fileobj=io.BytesIO(body), mode="r:") as tar:
        return {info.name: info for info in tar}


@pytest.mark.spec("req-tap-backup-volumes-1")
def test_each_volume_is_taken_as_the_filesystem_holds_it(taken: tuple[Path, list[str]]) -> None:
    members = _members(taken[0])
    files = _tar_names(members[backup.FILES_TAR])
    assert set(files) == {"objects", "objects/ab", "objects/ab/v1"}  # lost+found is the filesystem's
    plugins = _tar_names(members[backup.PLUGIN_DATA_TAR])
    assert plugins["alpha/state/current"].issym() and plugins["alpha/state/current"].linkname == "db.sqlite"
    assert plugins["alpha/state/db.sqlite"].size == len(b"plugin state\n")


@pytest.mark.spec("req-tap-backup-volumes-2")
@pytest.mark.parametrize("kind", ["link", "missing", "file"])
def test_a_volume_root_that_is_not_a_directory_refuses(tmp_path: Path, kind: str) -> None:
    root = tmp_path / "root"
    if kind == "link":
        (tmp_path / "real").mkdir()
        root.symlink_to(tmp_path / "real")
    elif kind == "file":
        root.write_text("x")
    with pytest.raises(backup.BackupError, match="is configured but"):
        backup.tar_tree(root, tmp_path / "out.tar", "file-store")


@pytest.mark.spec("req-tap-backup-volumes-2")
@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every file")
def test_a_file_that_cannot_be_read_stops_the_backup(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (root / "locked").write_text("x")
    (root / "locked").chmod(0)
    try:
        with pytest.raises(backup.BackupError, match="locked cannot be read"):
            backup.tar_tree(root, tmp_path / "out.tar", "plugin-data")
    finally:
        (root / "locked").chmod(0o600)


@pytest.mark.spec("req-tap-backup-verify-2")
def test_verify_refuses_a_volume_tar_that_could_not_be_restored_safely(
    taken: tuple[Path, list[str]], tmp_path: Path
) -> None:
    hostile = io.BytesIO()
    with tarfile.open(fileobj=hostile, mode="w") as tar:
        link = tarfile.TarInfo("escape")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        tar.addfile(link)
    forged = _rewritten(taken[0], tmp_path / "forged.tar.zst", {backup.FILES_TAR: hostile.getvalue()}, resum=True)
    with pytest.raises(backup.BackupError, match="cannot be restored safely"):
        backup.verify(forged, expected_digest=None)


@pytest.mark.spec("req-tap-backup-verify-3")
def test_verify_extract_keeps_what_it_checked(taken: tuple[Path, list[str]], tmp_path: Path) -> None:
    out = tmp_path / "extracted"
    backup.verify(taken[0], expected_digest=None, extract_to=out)
    assert out.stat().st_mode & 0o777 == 0o700
    assert (out / backup.ENV_FILE).read_bytes() == _members(taken[0])[backup.ENV_FILE]
    with pytest.raises(backup.Refused, match="already exists"):
        backup.verify(taken[0], expected_digest=None, extract_to=out)


# --- the with-secrets form (owner rulings Q412, Q416) ---------------------------------------------


def _installation(root: Path, owner_password: str) -> dict[str, Any]:
    root.mkdir(parents=True, exist_ok=True)
    identity = {
        "schema": installation_identity.STATE_SCHEMA, "status": "active", "grid_id": GRID_ID,
        "activation_id": str(uuid.uuid7()), "secret_key": "minted-" + secrets.token_hex(8),
        "owner_password": owner_password, "search_password": "search-" + secrets.token_hex(8),
        "progress": {"activate": "done", "finish": "done"},
    }  # fmt: skip
    (root / installation_identity.IDENTITY_FILE).write_text(json.dumps(identity))
    return identity


def _with_secrets_scene(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[dict[str, str], dict[str, Any]]:
    """An operator_sso installation (identity in the installation volume), a secrets root with one envelope."""
    identity = _installation(tmp_path / "installation", urlsplit(os.environ["DATABASE_URL"]).password or "")
    root = tmp_path / "secrets-root"
    (root / "tap").mkdir(parents=True)
    (root / "tap" / "api.secret.json").write_text('{"scope": "tap", "key": "api"}\n')
    monkeypatch.setenv("TAP_SECRETS_ROOT", str(root))
    environ = _environ(TAP_BOOT_PROFILE="operator_sso", TAP_INSTALLATION_DIR=str(tmp_path / "installation"))
    return environ, identity


@pytest.mark.spec("req-tap-backup-secrets-1")
def test_with_secrets_carries_the_installation_the_secrets_root_and_the_secret_values(
    django_db_blocker: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environ, identity = _with_secrets_scene(tmp_path, monkeypatch)
    declared = ["--reason", "bare host", "--secrets", "include", "--encrypt"]
    with django_db_blocker.unblock():
        archive = _create(tmp_path / "out", declared=declared, environ=environ, passphrase=PASSPHRASE)
    assert "-with-secrets.tar.zst.tapenc" in archive.name
    out = tmp_path / "extracted"
    backup.verify(archive, expected_digest=None, keys=backup_crypto.KeyCache(PASSPHRASE.encode()), extract_to=out)
    manifest = json.loads((out / backup.MANIFEST).read_text())
    assert manifest["form"] == "with-secrets"
    for name in backup.SECRET_COMPONENTS:
        assert manifest["contents"][name]["state"] == "included", name
    assert set(_tar_names((out / backup.INSTALLATION_TAR).read_bytes())) == {installation_identity.IDENTITY_FILE}
    assert "tap/api.secret.json" in _tar_names((out / backup.SECRETS_ROOT_TAR).read_bytes())
    secret_env = (out / backup.SECRET_ENV_FILE).read_text()
    assert "SECRET_KEY='test-only-key-not-a-secret'" in secret_env
    assert identity["owner_password"] in secret_env  # DATABASE_URL in full
    assert "SECRET_KEY" not in (out / backup.ENV_FILE).read_text()


@pytest.mark.spec("req-tap-backup-secrets-2")
def test_no_secrets_never_reads_the_secrets_root_or_the_installation(
    taken: tuple[Path, list[str]], manifest: dict[str, Any]
) -> None:
    names = set(_members(taken[0]))
    assert not names & {backup.INSTALLATION_TAR, backup.SECRETS_ROOT_TAR, backup.SECRET_ENV_FILE}


# --- restore (owner rulings Q411, Q415) -----------------------------------------------------------


@contextlib.contextmanager
def _scratch_database(django_db_blocker: Any) -> Iterator[str]:
    """An empty database beside the test one, dropped afterwards: restore's target."""
    import psycopg
    from psycopg import sql

    name = f"tap_restore_{secrets.token_hex(4)}"
    with django_db_blocker.unblock():
        admin = _test_database_url()
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))  # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query — psycopg.sql.Identifier quotes the name
        try:
            yield urlunsplit(urlsplit(admin)._replace(path="/" + name))
        finally:
            with psycopg.connect(admin, autocommit=True) as conn:
                conn.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))  # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query — psycopg.sql.Identifier quotes the name


def _rows(url: str) -> dict[str, int]:
    import psycopg
    from psycopg import sql

    with psycopg.connect(url) as conn:
        tables = conn.execute(
            "SELECT schemaname, tablename FROM pg_tables WHERE schemaname NOT IN ('pg_catalog', 'information_schema')"
        ).fetchall()
        out = {}
        for schema, table in tables:
            query = sql.SQL("SELECT count(*) FROM {}.{}").format(sql.Identifier(schema), sql.Identifier(table))
            row = conn.execute(query).fetchone()  # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query — names quoted by psycopg.sql.Identifier
            out[f"{schema}.{table}"] = row[0] if row else 0
        return out


@pytest.mark.spec("req-tap-backup-restore-1")
@pytest.mark.spec("req-tap-backup-restore-2")
def test_restore_recreates_the_database_and_the_volumes_on_an_empty_target(
    django_db_blocker: Any, tmp_path: Path
) -> None:
    source = _volumes(tmp_path / "source")
    with django_db_blocker.unblock():
        archive = _create(tmp_path / "out", environ=_environ(**source))
    manifest = json.loads(_members(archive)[backup.MANIFEST])
    target = {"TAP_FILES_ROOT": str(tmp_path / "t-files"), "TAP_PLUGIN_DATA_ROOT": str(tmp_path / "t-plugins")}
    for root in target.values():
        Path(root).mkdir()
    printed: list[str] = []
    with _scratch_database(django_db_blocker) as url:
        environ = _environ(DATABASE_URL=url, **target)
        digest = json.loads(archive.with_name(archive.name + ".digest").read_text())["archive_digest"]
        backup.restore(
            archive, secrets="keep", keys=None, expected_digest=digest, trust_unanchored=False,
            secrets_staging=None, environ=environ, print_=printed.append,
        )  # fmt: skip
        assert _rows(url) == {name: entry["rows"] for name, entry in manifest["instance"]["tables"].items()}
        assert (tmp_path / "t-files" / "objects" / "ab" / "v1").read_bytes() == b"stored bytes\n"
        assert os.readlink(tmp_path / "t-plugins" / "alpha" / "state" / "current") == "db.sqlite"
        assert printed[-1].startswith(f"restored: {archive.name}")
        # The same target again: its volumes are no longer empty, so nothing is written.
        with pytest.raises(backup.Refused, match="is not empty"):
            backup.restore(archive, secrets="keep", keys=None, expected_digest=None, trust_unanchored=True, secrets_staging=None,
                           environ=environ, print_=printed.append)  # fmt: skip
        # Empty volumes, the loaded database: refused before any volume is written.
        fresh = {"TAP_FILES_ROOT": str(tmp_path / "f2"), "TAP_PLUGIN_DATA_ROOT": str(tmp_path / "p2")}
        for root in fresh.values():
            Path(root).mkdir()
        with pytest.raises(backup.Refused, match=r"holds \d+ relation"):
            backup.restore(archive, secrets="keep", keys=None, expected_digest=None, trust_unanchored=True, secrets_staging=None,
                           environ=_environ(DATABASE_URL=url, **fresh), print_=printed.append)  # fmt: skip
        assert not any(any(Path(root).iterdir()) for root in fresh.values())


@pytest.mark.spec("req-tap-backup-restore-3")
@pytest.mark.parametrize(
    ("secrets_mode", "change", "said"),
    [
        ("keep", {"VERSION": "0.0.1"}, "taken with TAP 0.0.1, and this is TAP"),
        ("keep", {"TAP_BACKUP_IMAGE_WEB": "sha256:other"}, "the web image differs"),
        ("keep", {"TAP_BACKUP_IMAGE_DB": ""}, "the db image differs"),
        ("keep", {"TAP_BOOT_PROFILE": "operator_sso"}, "this host boots 'operator_sso'"),
        ("install", {}, "needs a with-secrets archive"),
        ("keep", {"TAP_GRID_ID": str(uuid.uuid7())}, "this host is grid"),
        ("keep", {"TAP_FILES_ROOT": ""}, "TAP_FILES_ROOT is not set here"),
        ("keep", {"TAP_FILES_ROOT": "NONEMPTY"}, "is not empty"),
    ],
)
def test_restore_refuses_before_it_writes(
    taken: tuple[Path, list[str]], tmp_path: Path, secrets_mode: str, change: dict[str, str], said: str
) -> None:
    staging = tmp_path / "checked"
    backup.verify(taken[0], expected_digest=None, extract_to=staging)
    manifest = json.loads((staging / backup.MANIFEST).read_text())
    roots = {"TAP_FILES_ROOT": tmp_path / "files", "TAP_PLUGIN_DATA_ROOT": tmp_path / "plugins"}
    for root in roots.values():
        root.mkdir()
    environ = _environ(**{k: str(v) for k, v in roots.items()})
    if "VERSION" in change:
        manifest["instance"]["tap_version"] = change.pop("VERSION")
    if change.get("TAP_FILES_ROOT") == "NONEMPTY":
        (roots["TAP_FILES_ROOT"] / "left-over").write_text("x")
        change = {}
    environ.update(change)
    with pytest.raises(backup.Refused, match=said):
        backup.plan_restore(manifest, staging, secrets_mode, None, environ)


@pytest.mark.spec("req-tap-backup-restore-4")
def test_restore_with_secrets_installs_them_and_stamps_the_database(
    django_db_blocker: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tap import initialize

    environ, identity = _with_secrets_scene(tmp_path / "source", monkeypatch)
    declared = ["--reason", "bare host", "--secrets", "include", "--encrypt"]
    with django_db_blocker.unblock():
        archive = _create(tmp_path / "out", declared=declared, environ=environ, passphrase=PASSPHRASE)
    rekeyed: list[tuple[str, str]] = []
    # The test database's own role must keep its password: the re-key is recorded, not run.
    monkeypatch.setattr(initialize, "apply_owner_password", lambda _c, user, password: rekeyed.append((user, password)))
    empty_root = tmp_path / "target-secrets"
    empty_root.mkdir()
    monkeypatch.setenv("TAP_SECRETS_ROOT", str(empty_root))
    installation = tmp_path / "target-installation"
    installation.mkdir()
    stage = tmp_path / "out" / ".tap-restore-secrets"
    keys = backup_crypto.KeyCache(PASSPHRASE.encode())
    with _scratch_database(django_db_blocker) as url:
        target = {**environ, "DATABASE_URL": url, "TAP_INSTALLATION_DIR": str(installation)}
        backup.restore(archive, secrets="install", keys=keys, expected_digest=None, trust_unanchored=False, secrets_staging=stage,
                       environ=target, print_=lambda _l: None)  # fmt: skip
        import psycopg

        with psycopg.connect(url) as conn:
            row = conn.execute("SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = current_database()").fetchone()
        assert row is not None and row[0] == initialize.make_stamp(identity["activation_id"], GRID_ID)
    assert json.loads((installation / installation_identity.IDENTITY_FILE).read_text()) == identity
    assert (stage / "tap" / "api.secret.json").exists() and stage.stat().st_mode & 0o777 == 0o700
    assert [password for _user, password in rekeyed] == [identity["owner_password"]]
    checked = tmp_path / "checked"
    (tmp_path / "another").mkdir()
    backup.verify(archive, expected_digest=None, keys=keys, extract_to=checked)
    with pytest.raises(backup.Refused, match="already exists"):
        backup.plan_restore(
            json.loads((checked / backup.MANIFEST).read_text()), checked, "install", stage,
            {**target, "TAP_INSTALLATION_DIR": str(tmp_path / "another")},
        )  # fmt: skip


# --- scripts/tap-backup restore -------------------------------------------------------------------


def _run_restore(wrapper: Path, archive: Path, *args: str) -> subprocess.CompletedProcess[str]:
    argv = [str(wrapper), "restore", str(archive), "--", *args]
    env = {**os.environ, "PATH": f"{wrapper.parent.parent / 'bin'}:{os.environ['PATH']}"}
    return subprocess.run(argv, capture_output=True, text=True, check=False, env=env, stdin=subprocess.DEVNULL)  # nosec B603  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit — the wrapper under test


def _restore_scene(tmp_path: Path, *, run_status: int = 0) -> tuple[Path, Path, Path, Path]:
    archive = tmp_path / "backups" / f"tap-backup-{GRID_ID}-20261222T000000Z-with-secrets.tar.zst.tapenc"
    archive.parent.mkdir()
    archive.write_bytes(b"sealed")
    stage = archive.parent / ".tap-restore-secrets"
    check = archive.parent / ".tap-restore-check"
    host_secrets = tmp_path / "host-secrets"
    staged = (
        f"mkdir -m 0700 {check}; echo plain > {check}/env.txt; "
        f"mkdir -m 0700 {stage}; mkdir {stage}/tap; echo v > {stage}/tap/api.secret.json; "
    )
    wrapper, calls = _wrapper(
        tmp_path, services="web db", run_output="restored", run_status=run_status, run_extra=staged,
        secrets_bind=host_secrets,
    )  # fmt: skip
    return wrapper, calls, archive, host_secrets


@pytest.mark.spec("req-tap-backup-restore-5")
def test_the_wrapper_installs_the_staged_secrets_and_removes_the_stage(tmp_path: Path) -> None:
    wrapper, calls, archive, host_secrets = _restore_scene(tmp_path)
    done = _run_restore(wrapper, archive, "--secrets", "install")
    assert done.returncode == 0, done.stderr
    assert (host_secrets / "tap" / "api.secret.json").read_text() == "v\n"
    assert not (archive.parent / ".tap-restore-secrets").exists()
    assert not (archive.parent / ".tap-restore-check").exists()
    logged = calls.read_text()
    assert "--secrets-staging /tap-backups/.tap-restore-secrets" in logged
    assert "--check-staging /tap-backups/.tap-restore-check" in logged
    assert logged.splitlines()[-1] == "start web"


@pytest.mark.spec("req-tap-backup-restore-5")
def test_the_wrapper_removes_the_stage_when_restore_fails(tmp_path: Path) -> None:
    wrapper, calls, archive, host_secrets = _restore_scene(tmp_path, run_status=3)
    done = _run_restore(wrapper, archive, "--secrets", "install")
    assert done.returncode == 3
    assert not (archive.parent / ".tap-restore-secrets").exists()
    assert not (archive.parent / ".tap-restore-check").exists()  # the plaintext check copy too
    assert not host_secrets.exists()
    assert "start web" in calls.read_text().splitlines()


@pytest.mark.spec("req-tap-backup-restore-5")
@pytest.mark.parametrize("mode", ["install", "keep"])
@pytest.mark.parametrize("left", [".tap-restore-secrets", ".tap-restore-check"])
def test_the_wrapper_refuses_a_stage_a_failed_run_left(tmp_path: Path, mode: str, left: str) -> None:
    wrapper, calls, archive, _host = _restore_scene(tmp_path)
    (archive.parent / left).mkdir()
    (archive.parent / left / "marker").write_text("another run's")
    done = _run_restore(wrapper, archive, "--secrets", mode)
    assert done.returncode == 1 and "already exists" in done.stderr and "nothing was stopped" in done.stderr
    assert not any(line.startswith(("stop", "run ")) for line in (calls.read_text() if calls.exists() else "").splitlines())
    assert (archive.parent / left / "marker").read_text() == "another run's"  # never removed: not this run's


@pytest.mark.spec("req-tap-backup-restore-6")
def test_an_archive_from_before_0_10_is_refused_naming_its_version(taken: tuple[Path, list[str]], tmp_path: Path) -> None:
    members = _members(taken[0])
    old = json.loads(members[backup.MANIFEST])
    old["schema"] = "tap.backup-manifest/1"
    old["instance"]["tap_version"] = "0.9.2"
    forged = _rewritten(taken[0], tmp_path / "old.tar.zst", {backup.MANIFEST: (json.dumps(old) + "\n").encode()}, resum=True)
    with pytest.raises(backup.Refused, match=r"tap\.backup-manifest/1 \(TAP 0\.9\.2\).*no restore across versions"):
        backup.verify(forged, expected_digest=None)


# --- round 1 of the review on tap#2179 ------------------------------------------------------------


@pytest.mark.spec("req-tap-backup-encryption-4")
def test_the_wrapper_hands_its_standard_input_to_the_tool(tmp_path: Path) -> None:
    """A piped --passphrase-stdin line reaches the container: the lock step never takes fd 0."""
    canary = "canary-" + secrets.token_hex(4)
    reads = tmp_path / "stdin-seen"
    line = f"archive: /tap-backups/tap-backup-{GRID_ID}-20261222T000000Z-no-secrets.tar.zst"
    wrapper, _calls = _wrapper(
        tmp_path, services="web db", run_output=line, run_extra=f"read -r seen; printf '%s' \"$seen\" > {reads}; "
    )
    done = _run_wrapper(wrapper, tmp_path / "out", stdin=canary + "\n")
    assert done.returncode == 0, done.stderr
    assert reads.read_text() == canary


@pytest.mark.spec("req-tap-backup-volumes-2")
def test_create_refuses_a_volume_its_restore_would_refuse(django_db_blocker: Any, tmp_path: Path) -> None:
    roots = _volumes(tmp_path / "source")
    (Path(roots["TAP_PLUGIN_DATA_ROOT"]) / "alpha" / "escape").symlink_to("/etc/hostname")
    with django_db_blocker.unblock(), pytest.raises(backup.BackupError, match="restore would refuse, so no archive"):
        _create(tmp_path / "out", environ=_environ(**roots))
    assert not [name for name in _left(tmp_path / "out") if name.startswith("tap-backup-")]


@pytest.mark.spec("req-tap-backup-restore-3")
def test_install_refuses_a_host_whose_environment_names_another_grid(
    django_db_blocker: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "secrets-root"
    (root / "tap").mkdir(parents=True)
    (root / "tap" / "api.secret.json").write_text('{"scope": "tap", "key": "api"}\n')
    monkeypatch.setenv("TAP_SECRETS_ROOT", str(root))
    declared = ["--reason", "env grid", "--secrets", "include", "--encrypt"]
    with django_db_blocker.unblock():
        archive = _create(tmp_path / "out", declared=declared, passphrase=PASSPHRASE)
    keys = backup_crypto.KeyCache(PASSPHRASE.encode())
    checked = tmp_path / "checked"
    backup.verify(archive, expected_digest=None, keys=keys, extract_to=checked)
    manifest = json.loads((checked / backup.MANIFEST).read_text())
    empty = tmp_path / "target-secrets"
    empty.mkdir()
    monkeypatch.setenv("TAP_SECRETS_ROOT", str(empty))
    roots = {"TAP_FILES_ROOT": tmp_path / "f", "TAP_PLUGIN_DATA_ROOT": tmp_path / "p"}
    for path in roots.values():
        path.mkdir()
    environ = _environ(TAP_GRID_ID=str(uuid.uuid7()), **{k: str(v) for k, v in roots.items()})
    with pytest.raises(backup.Refused, match="this host's environment sets grid"):
        backup.plan_restore(manifest, checked, "install", tmp_path / "stage", environ)
    # The archive's own grid in the environment is accepted.
    backup.plan_restore(manifest, checked, "install", tmp_path / "stage", {**environ, "TAP_GRID_ID": GRID_ID})


@pytest.mark.spec("req-tap-backup-restore-5")
def test_restore_refuses_a_check_directory_that_exists(taken: tuple[Path, list[str]], tmp_path: Path) -> None:
    left = tmp_path / "check"
    left.mkdir()
    with pytest.raises(backup.Refused, match="already exists"):
        backup.restore(taken[0], secrets="keep", keys=None, expected_digest=None, trust_unanchored=True, secrets_staging=None,
                       environ=_environ(), print_=lambda _l: None, check_staging=left)  # fmt: skip


def test_a_plaintext_directory_that_cannot_be_removed_is_never_silent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(_path: Any) -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr("tap.backup.shutil.rmtree", refuse)
    with pytest.raises(backup.BackupError, match="holds the archive in the clear"):
        backup._remove_plaintext(tmp_path, failing=False)
    backup._remove_plaintext(tmp_path, failing=True)  # beside another error: printed, not raised
    assert "holds the archive in the clear" in capsys.readouterr().err


# --- round 2 of the review on tap#2179 ------------------------------------------------------------


@pytest.mark.spec("req-tap-backup-declarations-2")
def test_a_plaintext_with_secrets_archive_is_never_read(taken: tuple[Path, list[str]], tmp_path: Path) -> None:
    """Q416 on the read side: an archive another writer made with secrets in the clear is refused."""
    manifest = json.loads(_members(taken[0])[backup.MANIFEST])
    manifest["form"] = backup.FORMS["include"]
    for name in backup.SECRET_COMPONENTS:
        manifest["contents"][name] = {"state": "none-exists", "note": "forged"}
    forged = _rewritten(
        taken[0], tmp_path / "forged.tar.zst", {backup.MANIFEST: (json.dumps(manifest) + "\n").encode()}, resum=True
    )
    with pytest.raises(backup.Refused, match="with-secrets and not encrypted"):
        backup.verify(forged, expected_digest=None)


@pytest.mark.spec("req-tap-backup-restore-3")
def test_install_checks_an_environment_grid_whatever_the_key_declares(
    django_db_blocker: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A record with ``grid_id: environment`` and a minted key still boots the environment's grid."""
    root = tmp_path / "secrets-root"
    (root / "tap").mkdir(parents=True)
    (root / "tap" / "api.secret.json").write_text('{"scope": "tap", "key": "api"}\n')
    monkeypatch.setenv("TAP_SECRETS_ROOT", str(root))
    with django_db_blocker.unblock():
        archive = _create(tmp_path / "out", declared=["--reason", "mixed", "--secrets", "include", "--encrypt"],
                          passphrase=PASSPHRASE)  # fmt: skip
    checked = tmp_path / "checked"
    backup.verify(archive, expected_digest=None, keys=backup_crypto.KeyCache(PASSPHRASE.encode()), extract_to=checked)
    manifest = json.loads((checked / backup.MANIFEST).read_text())
    empty = tmp_path / "target-secrets"
    empty.mkdir()
    monkeypatch.setenv("TAP_SECRETS_ROOT", str(empty))
    mixed = installation_identity.IdentityDeclaration(profile_id="core_dev", grid_id="environment", key_source="mint")
    assert mixed.needs_initializer  # the case the first version of the check skipped
    monkeypatch.setattr(installation_identity, "read_declaration", lambda _profile: mixed)
    roots = {"TAP_FILES_ROOT": tmp_path / "f", "TAP_PLUGIN_DATA_ROOT": tmp_path / "p"}
    for path in roots.values():
        path.mkdir()
    installation = tmp_path / "installation"
    installation.mkdir()
    environ = _environ(TAP_GRID_ID=str(uuid.uuid7()), TAP_INSTALLATION_DIR=str(installation),
                       **{k: str(v) for k, v in roots.items()})  # fmt: skip
    with pytest.raises(backup.Refused, match="this host's environment sets grid"):
        backup.plan_restore(manifest, checked, "install", tmp_path / "stage", environ)


@pytest.mark.spec("req-tap-backup-restore-5")
def test_a_stage_that_cannot_be_removed_still_restarts_the_services(tmp_path: Path) -> None:
    wrapper, calls, archive, _host = _restore_scene(tmp_path, run_status=3)
    rm = wrapper.parent.parent / "bin" / "rm"
    rm.write_text("#!/usr/bin/env bash\necho \"rm $*\" >&2\nexit 1\n")
    rm.chmod(0o755)
    done = _run_restore(wrapper, archive, "--secrets", "install")
    assert done.returncode != 0
    assert "could not be removed" in done.stderr
    assert "start web" in calls.read_text().splitlines()


# --- round 3 of the review on tap#2179 ------------------------------------------------------------


@pytest.mark.spec("req-tap-backup-secrets-1")
def test_an_environment_identity_leaves_a_mounted_installation_volume_out(
    django_db_blocker: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A record taking grid id and key from the environment owns no installation volume: a leftover one
    mounted here is another installation's, and its passwords never leave the host."""
    assert not installation_identity.read_declaration("core_dev").needs_initializer
    leftover = _installation(tmp_path / "leftover", "another-installations-" + secrets.token_hex(8))
    monkeypatch.setenv("TAP_SECRETS_ROOT", str(tmp_path / "no-secrets-root"))
    environ = _environ(TAP_INSTALLATION_DIR=str(tmp_path / "leftover"))
    declared = ["--reason", "leftover", "--secrets", "include", "--encrypt"]
    with django_db_blocker.unblock():
        archive = _create(tmp_path / "out", declared=declared, environ=environ, passphrase=PASSPHRASE)
    out = tmp_path / "extracted"
    backup.verify(archive, expected_digest=None, keys=backup_crypto.KeyCache(PASSPHRASE.encode()), extract_to=out)
    manifest = json.loads((out / backup.MANIFEST).read_text())
    assert manifest["contents"]["installation"]["state"] == "none-exists"
    assert not (out / backup.INSTALLATION_TAR).exists()
    assert leftover["owner_password"] not in "".join(
        p.read_text(errors="replace") for p in out.rglob("*") if p.is_file() and p.suffix != ".dump"
    )


@pytest.mark.spec("req-tap-backup-restore-3")
def test_an_archived_identity_of_another_grid_is_refused_before_anything_is_written(
    django_db_blocker: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environ, _identity = _with_secrets_scene(tmp_path, monkeypatch)
    declared = ["--reason", "mismatch", "--secrets", "include", "--encrypt"]
    with django_db_blocker.unblock():
        archive = _create(tmp_path / "out", declared=declared, environ=environ, passphrase=PASSPHRASE)
    checked = tmp_path / "checked"
    backup.verify(archive, expected_digest=None, keys=backup_crypto.KeyCache(PASSPHRASE.encode()), extract_to=checked)
    manifest = json.loads((checked / backup.MANIFEST).read_text())
    other = dict(json.loads((tmp_path / "installation" / installation_identity.IDENTITY_FILE).read_text()))
    other["grid_id"] = str(uuid.uuid7())
    body = json.dumps(other).encode()
    with tarfile.open(checked / backup.INSTALLATION_TAR, mode="w") as tar:
        info = tarfile.TarInfo(installation_identity.IDENTITY_FILE)
        info.size = len(body)
        tar.addfile(info, io.BytesIO(body))
    target = tmp_path / "target-installation"
    target.mkdir()
    empty_secrets = tmp_path / "target-secrets"
    empty_secrets.mkdir()
    monkeypatch.setenv("TAP_SECRETS_ROOT", str(empty_secrets))
    restore_env = _environ(TAP_BOOT_PROFILE="operator_sso", TAP_INSTALLATION_DIR=str(target))
    with pytest.raises(backup.Refused, match="installation volume holds grid .* another installation's"):
        backup.plan_restore(manifest, checked, "install", tmp_path / "stage", restore_env)
    assert not any(target.iterdir())


@pytest.mark.spec("req-tap-backup-restore-3")
def test_a_restored_volume_keeps_its_permission_bits(tmp_path: Path) -> None:
    source = tmp_path / "source"
    (source / "locked").mkdir(parents=True)
    (source / "locked" / "inner").write_bytes(b"inner\n")
    (source / "read-only").write_bytes(b"kept read-only\n")
    (source / "read-only").chmod(0o444)
    (source / "run.sh").write_bytes(b"#!/bin/sh\n")
    (source / "run.sh").chmod(0o750)
    (source / "locked" / "inner").chmod(0o400)
    (source / "locked").chmod(0o550)
    tar_path = tmp_path / "volume.tar"
    try:
        with tarfile.open(tar_path, mode="w") as tar:
            for name in ("locked", "read-only", "run.sh"):
                tar.add(source / name, arcname=name)
        root = tmp_path / "root"
        backup._extract_tree(tar_path, root)
        modes = {n: (root / n).stat().st_mode & 0o777 for n in ("locked", "locked/inner", "read-only", "run.sh")}
        assert modes == {"locked": 0o550, "locked/inner": 0o400, "read-only": 0o444, "run.sh": 0o750}
    finally:
        for base in (source, tmp_path / "root"):
            if (base / "locked").exists():
                (base / "locked").chmod(0o750)


@pytest.mark.spec("req-tap-backup-restore-6")
def test_an_archive_in_the_old_layout_is_refused_by_its_version(tmp_path: Path) -> None:
    """A pre-0.10 archive with its own members (files/, installation/) is refused naming its version,
    not for a member the new layout does not have."""
    old = {"schema": "tap.backup-manifest/1", "instance": {"tap_version": "0.9.2"}}
    archive = _repack(tmp_path / "old.tar.zst", [
        _file(backup.MANIFEST, (json.dumps(old) + "\n").encode()),
        _file(backup.SUMS, b""),
        _file("files/objects/ab/v1", b"stored bytes\n"),
        _file("installation/identity.json", b"{}\n"),
    ])  # fmt: skip
    with pytest.raises(backup.Refused, match=r"tap\.backup-manifest/1 \(TAP 0\.9\.2\).*no restore across versions"):
        backup.verify(archive, expected_digest=None)


# --- owner rulings Q431 and Q432a ------------------------------------------------------------------


@pytest.mark.spec("req-tap-backup-restore-8")
def test_an_unencrypted_restore_needs_a_digest_or_a_declared_trust(taken: tuple[Path, list[str]], tmp_path: Path) -> None:
    """Q431: nothing is read, created or stopped for an unanchored unencrypted archive unless declared."""
    check = tmp_path / "check"
    with pytest.raises(backup.Refused, match="no --expected-digest was given.*--trust-unanchored"):
        backup.restore(taken[0], secrets="keep", keys=None, expected_digest=None, trust_unanchored=False,
                       secrets_staging=None, environ=_environ(), print_=lambda _l: None, check_staging=check)  # fmt: skip
    assert not check.exists()
    parser = backup.build_parser()
    assert parser.parse_args(["restore", "a", "--secrets", "keep", "--trust-unanchored"]).trust_unanchored
    assert not parser.parse_args(["restore", "a", "--secrets", "keep"]).trust_unanchored


@pytest.mark.spec("req-tap-backup-encryption-2")
@pytest.mark.parametrize("count", [_FAST, 600_001, 2**31])
def test_a_header_with_another_iteration_count_is_refused_before_any_key_is_derived(
    monkeypatch: pytest.MonkeyPatch, count: int
) -> None:
    """Q432a: the reader derives a key only at the count this version writes, so a header cannot set the work."""
    original = _seal(b"x")
    start = len(backup_crypto.MAGIC) + 4
    body = original[start : _header_size(original)].replace(b'"iterations":1000', f'"iterations":{count}'.encode())
    sealed = backup_crypto.MAGIC + len(body).to_bytes(4, "big") + body + original[_header_size(original) :]
    derived: list[int] = []

    def derive_key(_passphrase: bytes, _salt: bytes, iterations: int) -> bytes:
        derived.append(iterations)
        return bytes(32)

    monkeypatch.setattr(backup_crypto, "derive_key", derive_key)
    keys = backup_crypto.KeyCache(backup_crypto.check_passphrase(PASSPHRASE))
    with pytest.raises(backup_crypto.EncryptionError, match="at 600000 iterations"):
        backup_crypto.OpeningReader(io.BytesIO(sealed), keys, "test").read()
    assert derived == []
