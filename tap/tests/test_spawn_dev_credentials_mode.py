"""Spawn writes `.dev-credentials` owner-only (req-dev-multisession-admin-bootstrap-7).

`scripts/spawn-session.sh` stands up real containers, so these tests do not run it end to end. They cut the
script's own `.dev-credentials` block out of the file (between its BEGIN/END markers) and run exactly that
block under bash in a scratch directory with a permissive umask, so a regression to a bare `cat >` redirect
fails here rather than leaving a world-readable password on a developer's disk.
"""

from __future__ import annotations

import stat
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "spawn-session.sh"
BEGIN = "# BEGIN dev-credentials write\n"
END = "# END dev-credentials write\n"

# A placeholder value, not a real credential: the test only checks where it lands and with what mode.
_ADMIN_VALUE = "placeholder-admin-value"


def _block() -> str:
    text = SCRIPT.read_text(encoding="utf-8")
    assert text.count(BEGIN) == 1 and text.count(END) == 1, "the .dev-credentials block markers moved"
    return text.split(BEGIN, 1)[1].split(END, 1)[0]


def _run(workdir: Path) -> subprocess.CompletedProcess[str]:
    script = (
        "set -euo pipefail\numask 022\n"
        f"ADMIN_PASSWORD={_ADMIN_VALUE}\nADMIN_EMAIL=admin@t.tap.localhost\nSESSION_NAME=t\n" + _block()
    )
    return subprocess.run(  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit — the script is the spawn script's own block plus fixed constants from this module; running it under bash IS the test; argv list  # nosec B603 B607  # noqa: S603 S607
        ["bash", "-c", script], cwd=workdir, capture_output=True, text=True, check=False, timeout=30
    )


def test_the_block_writes_through_a_temp_file_not_a_bare_redirect() -> None:
    block = _block()
    assert "cat > .dev-credentials" not in block
    assert 'chmod 600 "$CREDS_TMP"' in block
    assert block.index('chmod 600 "$CREDS_TMP"') < block.index('cat > "$CREDS_TMP"')


@pytest.mark.spec("req-dev-multisession-admin-bootstrap-7")
def test_credentials_file_is_owner_only_under_a_permissive_umask(tmp_path: Path) -> None:
    run = _run(tmp_path)
    assert run.returncode == 0, run.stderr
    creds = tmp_path / ".dev-credentials"
    assert stat.S_IMODE(creds.stat().st_mode) == 0o600
    assert f"DJANGO_SUPERUSER_PASSWORD={_ADMIN_VALUE}\n" in creds.read_text(encoding="utf-8")
    assert sorted(p.name for p in tmp_path.iterdir()) == [".dev-credentials"], "the temp file was left behind"


@pytest.mark.spec("req-dev-multisession-admin-bootstrap-7")
def test_a_wider_older_copy_is_replaced_owner_only(tmp_path: Path) -> None:
    old = tmp_path / ".dev-credentials"
    old.write_text("DJANGO_SUPERUSER_PASSWORD=from-an-earlier-spawn\n", encoding="utf-8")
    old.chmod(0o644)
    run = _run(tmp_path)
    assert run.returncode == 0, run.stderr
    assert stat.S_IMODE(old.stat().st_mode) == 0o600
    assert "from-an-earlier-spawn" not in old.read_text(encoding="utf-8")


@pytest.mark.spec("req-dev-multisession-admin-bootstrap-7")
@pytest.mark.parametrize("kind", ["directory", "symlink-to-directory", "symlink-to-file", "dangling-symlink"])
def test_a_credentials_path_that_is_not_a_regular_file_is_refused(tmp_path: Path, kind: str) -> None:
    """`mv -f` onto a directory would move the password INTO it and report success."""
    creds = tmp_path / ".dev-credentials"
    elsewhere = tmp_path.parent / f"{tmp_path.name}-elsewhere"
    elsewhere.mkdir()
    if kind == "directory":
        creds.mkdir()
    elif kind == "symlink-to-directory":
        creds.symlink_to(elsewhere, target_is_directory=True)
    elif kind == "symlink-to-file":
        (elsewhere / "target").write_text("kept\n", encoding="utf-8")
        creds.symlink_to(elsewhere / "target")
    else:
        creds.symlink_to(elsewhere / "missing")
    before = sorted(p.name for p in tmp_path.iterdir())
    run = _run(tmp_path)
    assert run.returncode != 0
    assert "is not a regular file" in run.stderr
    assert sorted(p.name for p in tmp_path.iterdir()) == before, "a temp file was left behind"
    if kind == "directory":
        assert list(creds.iterdir()) == [], "the password was moved into the directory"
    assert _ADMIN_VALUE not in "".join(
        p.read_text(encoding="utf-8") for p in elsewhere.rglob("*") if p.is_file()
    ), "the password reached the link's target"
