"""`scripts/implements-tag` runs on exactly CI's Python minor (req-tap-traceability-minting-4).

The claim code hash is a digest of the AST, which differs between minors. On 2026-12-07 a host
`implements-tag --check` on Python 3.13 reported every claim current while CI's 3.14 failed the
staleness guards (PR# 1816 - tap; earlier tap#1409), because `scripts/py` accepts any interpreter
at or above the host syntax floor and tried `python3` first.

The behavioural tests run the real wrapper against stub interpreters on a PATH that holds
nothing else, so what they show is which command the wrapper chose to run the body with.
"""

from __future__ import annotations

import re
import shutil
import subprocess  # nosec B404 - runs the repository's own wrapper against stubs
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
WRAPPER = REPO_ROOT / "scripts" / "implements-tag"


def _ci_minor() -> str:
    with (REPO_ROOT / "pyproject.toml").open("rb") as fh:
        wanted = re.search(r"\d+\.\d+", tomllib.load(fh)["project"]["requires-python"])
    assert wanted
    return wanted.group(0)


@pytest.mark.spec("req-tap-traceability-minting-4")
def test_the_wrapper_restates_the_minor_pyproject_requires() -> None:
    """The wrapper picks its interpreter before any Python runs, so it restates the minor; held equal here."""
    text = WRAPPER.read_text(encoding="utf-8")
    stated = re.search(r"^_ci_python=(\d+\.\d+)", text, re.M)
    assert stated, "scripts/implements-tag must state _ci_python on its own line"
    assert stated.group(1) == _ci_minor()


def _stub(bin_dir: Path, name: str, version: str, marker: Path) -> None:
    """An interpreter that reports `version` to the probe and records its name when asked to run the body."""
    script = bin_dir / name
    script.write_text(
        "#!/bin/sh\n"
        f'if [ "$1" = -c ]; then echo {version}; exit 0; fi\n'
        f'echo "{name} $*" > "{marker}"\n'
        "while read -r _; do :; done\n",  # drain the heredoc with builtins: PATH holds only the stubs
        encoding="utf-8",
    )
    script.chmod(0o755)


def _run(tmp_path: Path, stubs: dict[str, str]) -> tuple[subprocess.CompletedProcess[str], str]:
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy2(WRAPPER, repo / "scripts" / "implements-tag")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    marker = tmp_path / "ran"
    git = shutil.which("git")
    assert git
    (bin_dir / "git").symlink_to(git)
    for name, version in stubs.items():
        _stub(bin_dir, name, version, marker)
    # The same bare env as the wrapper: an inherited GIT_DIR (a hook runs with one) would point init at the
    # outer repository (review of PR# 1829 - tap, tap#1836).
    subprocess.run(  # nosec B603  # nosemgrep - fixed argv
        [git, "init", "-q", str(repo)], env={"PATH": str(bin_dir), "HOME": str(tmp_path)}, check=True
    )
    bash = shutil.which("bash")
    assert bash
    result = subprocess.run(  # nosec B603  # nosemgrep - fixed argv: our own wrapper, stub PATH
        [bash, str(repo / "scripts" / "implements-tag"), "--check"],
        cwd=repo,
        env={"PATH": str(bin_dir), "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )
    return result, marker.read_text(encoding="utf-8").strip() if marker.exists() else ""


@pytest.mark.spec("req-tap-traceability-minting-4")
def test_a_host_python3_of_another_minor_is_passed_over(tmp_path: Path) -> None:
    """The PR# 1816 - tap host: `python3` is 3.13 and `python3.14` sits beside it."""
    minor = _ci_minor()
    result, ran = _run(tmp_path, {"python3": "3.13", f"python{minor}": minor})
    assert result.returncode == 0, result.stderr
    assert ran == f"python{minor} -m tap.implements_tag --check"


@pytest.mark.spec("req-tap-traceability-minting-4")
def test_without_that_minor_on_path_it_asks_uv_for_it(tmp_path: Path) -> None:
    minor = _ci_minor()
    result, ran = _run(tmp_path, {"python3": "3.13", "uv": "0"})
    assert result.returncode == 0, result.stderr
    assert ran == f"uv run --no-project --quiet --python {minor} -- python -m tap.implements_tag --check"


@pytest.mark.spec("req-tap-traceability-minting-4")
def test_with_neither_it_refuses_rather_than_hash_on_the_wrong_minor(tmp_path: Path) -> None:
    result, ran = _run(tmp_path, {"python3": "3.13"})
    assert result.returncode == 2
    assert ran == "", "nothing may run the body on the wrong minor"
    assert f"needs Python {_ci_minor()}" in result.stderr
