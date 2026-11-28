"""The layout seatbelt survives a worktree list longer than one write (req-dev-multisession-host-readiness-5).

`scripts/spawn-session.sh` stands up real containers, so these tests do not run it end to end. One test pins
the exact pipeline the seatbelt runs; the others run that same pipeline, under the script's own
`set -euo pipefail`, against a stand-in for `git worktree list --porcelain` that writes its first entry,
pauses, then writes past 4 KB. The pause makes the race deterministic: a reader that stops after one line has
closed the pipe before the second write (unified-systems-com/tap#1403).
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "spawn-session.sh"

FILTER = "sed -n '1s/^worktree //p'"

# A porcelain list: the primary clone first, then enough worktrees to pass 4 KB, flushed in two writes.
PRODUCER = r"""
printf 'worktree /home/dev/tap-sessions/main\nHEAD 0123456789abcdef0123456789abcdef01234567\nbranch refs/heads/main\n\n'
sleep 0.3
for i in $(seq 1 60); do
  printf 'worktree /home/dev/tap-sessions/session-%02d\nHEAD 0123456789abcdef0123456789abcdef01234567\nbranch refs/heads/session/session-%02d\n\n' "$i" "$i"
done
"""


def _seatbelt(reader: str) -> subprocess.CompletedProcess[str]:
    script = f'set -euo pipefail\nproducer() {{ {PRODUCER} }}\nPRIMARY_CLONE="$(producer | {reader})"\nprintf "%s" "$PRIMARY_CLONE"\n'
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False, timeout=30)


def test_the_script_runs_exactly_this_filter() -> None:
    """The seatbelt's stage after `worktree list --porcelain` is the literal below, so the cases run the script's own."""
    assert f'worktree list --porcelain | {FILTER})"' in SCRIPT.read_text(encoding="utf-8")


@pytest.mark.spec("req-dev-multisession-host-readiness-5")
def test_a_long_list_yields_the_primary_clone() -> None:
    run = _seatbelt(FILTER)
    assert run.returncode == 0, run.stderr
    assert run.stdout == "/home/dev/tap-sessions/main"


@pytest.mark.spec("req-dev-multisession-host-readiness-5")
def test_the_old_reader_dies_on_the_same_list() -> None:
    """The control: the pipeline this replaced ends the script with SIGPIPE's 141 on the same input."""
    run = _seatbelt("head -n 1 | cut -d' ' -f2-")
    assert run.returncode == 141


@pytest.mark.spec("req-dev-multisession-host-readiness-5")
def test_a_path_with_spaces_survives() -> None:
    script = (
        "set -euo pipefail\n"
        f"PRIMARY_CLONE=\"$(printf 'worktree /home/a dev/tap-sessions/main\\nHEAD 0\\n' | {FILTER})\"\n"
        'printf "%s" "$PRIMARY_CLONE"\n'
    )
    run = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False, timeout=30)
    assert run.returncode == 0, run.stderr
    assert run.stdout == "/home/a dev/tap-sessions/main"
