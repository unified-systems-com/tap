"""The entrypoint must not reuse packages compiled for a different image (tap#933).

The uv cache and the /app/.venv volume outlive the image. They hold packages compiled against
that image's system OpenSSL, and `uv sync` keeps an installed version it already has. After
Wolfi moved to OpenSSL 4.0, that served a 3.6-built `cryptography` beside a 4.0 CPython: two
OpenSSL cores, one fips.so, "unable to fetch drbg". `tap_clear_if_other_image` stamps the cache
with the image's identity (its seed manifest's hash) and empties both volumes when the stamp
does not match.

The function is extracted and run against temp directories, the same way
test_pr_review_triage.py runs its script's functions: no image, no Docker. Every outcome is
asserted, including the ones that must leave things alone.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ENTRYPOINT = REPO_ROOT / "docker" / "entrypoint.sh"
_FUNCTION = re.compile(r"^tap_clear_if_other_image\(\) \{.*?^\}$", re.DOTALL | re.MULTILINE)

pytestmark = pytest.mark.skipif(
    shutil.which("sha256sum") is None or shutil.which("bash") is None,
    reason="the entrypoint function uses bash and sha256sum, as the image does",
)


def _run_full(tmp: Path, manifest: Path) -> subprocess.CompletedProcess[str]:
    match = _FUNCTION.search(ENTRYPOINT.read_text(encoding="utf-8"))
    assert match, "tap_clear_if_other_image() not found in docker/entrypoint.sh"
    fn = tmp / "fn.sh"
    fn.write_text(match.group(0) + "\n", encoding="utf-8")
    return subprocess.run(
        ["bash", "-c", 'source "$1"; tap_clear_if_other_image "$2" "$3" "$4"', "_",
         str(fn), str(manifest), str(tmp / "cache"), str(tmp / "venv")],
        capture_output=True, text=True, check=True,
    )


def _run(tmp: Path, manifest: Path) -> str:
    match = _FUNCTION.search(ENTRYPOINT.read_text(encoding="utf-8"))
    assert match, "tap_clear_if_other_image() not found in docker/entrypoint.sh"
    fn = tmp / "fn.sh"
    fn.write_text(match.group(0) + "\n", encoding="utf-8")
    return subprocess.run(
        ["bash", "-c", 'source "$1"; tap_clear_if_other_image "$2" "$3" "$4"', "_",
         str(fn), str(manifest), str(tmp / "cache"), str(tmp / "venv")],
        capture_output=True, text=True, check=True,
    ).stdout.strip()


def _setup(tmp: Path, *, stamp: str | None, cached: bool = True) -> Path:
    manifest = tmp / "manifest.json"
    manifest.write_text('{"wheels": "this image"}', encoding="utf-8")
    cache, venv = tmp / "cache", tmp / "venv"
    cache.mkdir()
    (venv / "lib").mkdir(parents=True)
    (venv / "lib" / "cryptography.so").write_text("built for some image", encoding="utf-8")
    if cached:
        (cache / "wheels").mkdir()
        (cache / "wheels" / "cryptography.whl").write_text("cached", encoding="utf-8")
    if stamp is not None:
        (cache / ".tap-image-id").write_text(stamp + "\n", encoding="utf-8")
    return manifest


def _image_id(manifest: Path) -> str:
    return subprocess.run(["sha256sum", str(manifest)], capture_output=True, text=True, check=True).stdout.split()[0]


@pytest.mark.spec("req-dev-multisession-volumes-one-image-1")
def test_a_cache_from_another_image_is_emptied_with_the_venv(tmp_path: Path) -> None:
    """tap#933's exact shape: the stamp names a different image, so both volumes are cleared."""
    manifest = _setup(tmp_path, stamp="0" * 64)
    out = _run(tmp_path, manifest)

    assert out == _image_id(manifest)
    assert list((tmp_path / "cache").iterdir()) == []
    assert list((tmp_path / "venv").iterdir()) == []
    assert (tmp_path / "cache").is_dir() and (tmp_path / "venv").is_dir()  # mount points survive


@pytest.mark.spec("req-dev-multisession-volumes-one-image-1")
def test_an_unstamped_nonempty_cache_is_treated_as_another_image(tmp_path: Path) -> None:
    """Every cache filled before this check existed has no stamp; it must not be trusted."""
    manifest = _setup(tmp_path, stamp=None)
    _run(tmp_path, manifest)

    assert list((tmp_path / "cache").iterdir()) == []
    assert list((tmp_path / "venv").iterdir()) == []


@pytest.mark.spec("req-dev-multisession-volumes-one-image-1")
def test_a_cache_stamped_by_this_image_is_kept(tmp_path: Path) -> None:
    """The other branch: a matching stamp must leave both volumes untouched."""
    manifest = _setup(tmp_path, stamp=None)
    (tmp_path / "cache" / ".tap-image-id").write_text(_image_id(manifest) + "\n", encoding="utf-8")

    _run(tmp_path, manifest)

    assert (tmp_path / "cache" / "wheels" / "cryptography.whl").exists()
    assert (tmp_path / "venv" / "lib" / "cryptography.so").exists()


@pytest.mark.spec("req-dev-multisession-volumes-one-image-1")
def test_a_stale_venv_is_cleared_even_when_the_cache_is_empty(tmp_path: Path) -> None:
    """A venv volume can outlive its cache volume; with nothing stamped, its packages are unvouched."""
    manifest = _setup(tmp_path, stamp=None, cached=False)
    _run(tmp_path, manifest)

    assert list((tmp_path / "venv").iterdir()) == []
    assert (tmp_path / "cache").is_dir()


@pytest.mark.spec("req-dev-multisession-volumes-one-image-1")
def test_an_image_without_a_manifest_wipes_nothing(tmp_path: Path) -> None:
    """A legacy image has no identity to compare against, so it must not guess."""
    _setup(tmp_path, stamp="0" * 64)
    out = _run(tmp_path, tmp_path / "no-such-manifest.json")

    assert out == ""
    assert (tmp_path / "cache" / "wheels" / "cryptography.whl").exists()
    assert (tmp_path / "venv" / "lib" / "cryptography.so").exists()


@pytest.mark.spec("req-dev-multisession-volumes-one-image-2")
def test_a_stamp_that_is_not_a_digest_clears_and_is_never_logged(tmp_path: Path) -> None:
    """The stamp sits in a volume: arbitrary text in it counts as no stamp and never reaches the log."""
    manifest = _setup(tmp_path, stamp="sensitive-test-value\x1b[31m")
    result = _run_full(tmp_path, manifest)

    assert "sensitive-test-value" not in result.stderr
    assert list((tmp_path / "venv").iterdir()) == []


@pytest.mark.spec("req-dev-multisession-volumes-one-image-2")
def test_a_symlinked_stamp_is_not_followed(tmp_path: Path) -> None:
    """A symlink pointing at a real digest elsewhere is still no stamp; the volumes are cleared."""
    manifest = _setup(tmp_path, stamp=None)
    target = tmp_path / "elsewhere"
    target.write_text(_image_id(manifest) + "\n", encoding="utf-8")
    (tmp_path / "cache" / ".tap-image-id").symlink_to(target)

    _run(tmp_path, manifest)

    assert list((tmp_path / "venv").iterdir()) == []


@pytest.mark.spec("req-dev-multisession-volumes-one-image-2")
def test_a_valid_foreign_stamp_is_logged_as_a_short_prefix_only(tmp_path: Path) -> None:
    """Even a well-formed digest from another image is logged as 12 characters, not in full."""
    manifest = _setup(tmp_path, stamp="a" * 64)
    result = _run_full(tmp_path, manifest)

    assert "stamp aaaaaaaaaaaa," in result.stderr
    assert "a" * 13 not in result.stderr


# --- Issue# 1626 - tap: a wheel copied in from /tmp keeps the old container's label -------------

_BUILD_TMP = re.compile(r"^tap_build_tmp\(\) \{.*?^\}$", re.DOTALL | re.MULTILINE)


def _build_tmp(tmp: Path, cache: Path) -> subprocess.CompletedProcess[str]:
    match = _BUILD_TMP.search(ENTRYPOINT.read_text(encoding="utf-8"))
    assert match, "tap_build_tmp() not found in docker/entrypoint.sh"
    fn = tmp / "build_tmp.sh"
    fn.write_text(match.group(0) + "\n", encoding="utf-8")
    return subprocess.run(
        ["bash", "-c", 'source "$1"; tap_build_tmp "$2"', "_", str(fn), str(cache)],
        capture_output=True, text=True, check=False,
    )


@pytest.mark.spec("req-dev-multisession-volumes-one-image-4")
def test_the_build_temp_directory_is_inside_the_cache_volume(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    cache.mkdir()

    result = _build_tmp(tmp_path, cache)

    assert result.returncode == 0
    made = Path(result.stdout.strip())
    assert made.is_dir() and not made.is_symlink()
    assert made.parent == cache
    # The point of the directory: a build backend's os.replace into the cache is a rename.
    assert made.stat().st_dev == cache.stat().st_dev
    assert made.stat().st_mode & 0o777 == 0o700


@pytest.mark.spec("req-dev-multisession-volumes-one-image-4")
def test_an_earlier_starts_build_temp_directory_is_removed(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    leftover = cache / ".tap-build-tmp.aaaaaa" / "tmpabc.whl"
    leftover.parent.mkdir(parents=True)
    leftover.write_text("half a wheel", encoding="utf-8")

    result = _build_tmp(tmp_path, cache)

    assert result.returncode == 0
    assert not leftover.parent.exists()
    assert [p.name for p in cache.iterdir()] == [Path(result.stdout.strip()).name]


@pytest.mark.spec("req-dev-multisession-volumes-one-image-4")
def test_a_link_left_in_the_volume_is_never_the_build_temp_directory(tmp_path: Path) -> None:
    """A link under the directory's name is removed as a link; its target is not touched or used."""
    cache = tmp_path / "cache"
    cache.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "keep").write_text("not ours", encoding="utf-8")
    (cache / ".tap-build-tmp.aaaaaa").symlink_to(elsewhere)

    result = _build_tmp(tmp_path, cache)

    assert result.returncode == 0
    made = Path(result.stdout.strip())
    assert made.resolve() == made and made.parent == cache
    assert not (cache / ".tap-build-tmp.aaaaaa").exists()
    assert (elsewhere / "keep").read_text(encoding="utf-8") == "not ours"


@pytest.mark.spec("req-dev-multisession-volumes-one-image-4")
@pytest.mark.skipif(os.geteuid() == 0, reason="root writes into a read-only directory")
def test_a_cache_that_cannot_hold_the_directory_fails(tmp_path: Path) -> None:
    not_a_directory = tmp_path / "file"
    not_a_directory.write_text("", encoding="utf-8")
    read_only = tmp_path / "cache"
    read_only.mkdir()
    read_only.chmod(0o555)
    try:
        results = [_build_tmp(tmp_path, not_a_directory), _build_tmp(tmp_path, read_only)]
    finally:
        read_only.chmod(0o755)

    for result in results:
        assert result.returncode != 0
        assert result.stdout == ""


@pytest.mark.spec("req-dev-multisession-volumes-one-image-5")
def test_every_boot_install_builds_in_the_cache_volume() -> None:
    """Each uv call up to and including pre-boot runs with the build temp directory."""
    text = ENTRYPOINT.read_text(encoding="utf-8")
    installs = [
        line for line in text.splitlines()
        if not line.lstrip().startswith("#")
        and re.search(r"\buv sync --all-packages 2>|\buv pip install --python|\buv run python -m tap\.fips|\buv run python -m tap\.preboot --profile \"\$BOOT_PROFILE_ID\"\)", line)
    ]
    assert len(installs) == 4, installs
    for line in installs:
        assert 'TMPDIR="${_tap_build_tmp:-${TMPDIR:-/tmp}}" uv ' in line, line
    # No uv call after pre-boot is included: those start long-running processes.
    assert "_tap_build_tmp" not in text.split('uv run python -m tap.preboot --profile "$BOOT_PROFILE_ID")', 1)[1]
    # Made after the seed step, which needs an empty cache to copy into.
    assert text.index("cp -r /opt/uv-cache-seed/.") < text.index('_tap_build_tmp="$(tap_build_tmp')


def _clear(tmp: Path, manifest: Path) -> subprocess.CompletedProcess[str]:
    """Run the clear with emit_abort defined, as the entrypoint has it; never raises on failure."""
    match = _FUNCTION.search(ENTRYPOINT.read_text(encoding="utf-8"))
    assert match
    fn = tmp / "fn.sh"
    fn.write_text('emit_abort() { echo "TAP-ABORT: $1: $2" >&2; }\n' + match.group(0) + "\n", encoding="utf-8")
    return subprocess.run(
        ["bash", "-c", 'source "$1"; tap_clear_if_other_image "$2" "$3" "$4"', "_",
         str(fn), str(manifest), str(tmp / "cache"), str(tmp / "venv")],
        capture_output=True, text=True, check=False,
    )


def _hold_a_file(root: Path) -> Path:
    """A file its directory will not let go of: what a foreign label does to a wheel, done with modes."""
    held = root / "sdists" / "editable"
    held.mkdir(parents=True)
    (held / "plugin-0.0.1.whl").write_text("wheel", encoding="utf-8")
    # A name from the volume cannot start a line of its own in the log.
    (held / "x\nTAP-ABORT: fips: forged").write_text("", encoding="utf-8")
    held.chmod(0o555)
    return held


@pytest.mark.spec("req-dev-multisession-volumes-one-image-3")
@pytest.mark.skipif(os.geteuid() == 0, reason="root deletes through a read-only directory")
def test_what_the_cache_clear_cannot_delete_is_set_aside_and_the_start_goes_on(tmp_path: Path) -> None:
    manifest = _setup(tmp_path, stamp="a" * 64)
    cache = tmp_path / "cache"
    _hold_a_file(cache)
    try:
        result = _clear(tmp_path, manifest)
        aside = list((cache / ".tap-left-behind").glob("*/sdists/editable/plugin-0.0.1.whl"))
        top = sorted(p.name for p in cache.iterdir())
        # The next image change meets the same file again, and goes on again.
        manifest.write_text('{"wheels": "a third image"}', encoding="utf-8")
        again = _clear(tmp_path, manifest)
        top_again = sorted(p.name for p in cache.iterdir())
    finally:
        for stuck in cache.glob(".tap-left-behind/*/sdists/editable"):
            stuck.chmod(0o755)

    assert result.returncode == 0, result.stderr
    assert re.fullmatch(r"[0-9a-f]{64}", result.stdout.strip())
    assert top == [".tap-left-behind"]
    assert len(aside) == 1
    assert not list((tmp_path / "venv").iterdir())
    assert "TAP-ABORT: cache-clear" not in result.stderr
    listing, warn = result.stderr.split("left behind", 1)[1].rsplit("==> WARN: cache-clear:", 1)
    assert not [line for line in listing.splitlines()[1:] if not line.startswith("    ")]
    assert f"this process is uid={os.geteuid()} " in result.stderr
    # Mode, owner and label of what was left: the read-only directory, and the file it held.
    assert re.search(rf"^    40555 {os.geteuid()} \d+ \S+ '.*/sdists/editable'$", listing, re.MULTILINE)
    assert re.search(rf"^    100\d\d\d {os.geteuid()} \d+ \S+ '.*/plugin-0\.0\.1\.whl'$", listing, re.MULTILINE)
    assert "\\nTAP-ABORT: fips: forged'" in listing
    # Only the volume that was not emptied is listed.
    assert str(tmp_path / "venv") not in listing
    assert "set aside" in warn and "volume rm" in warn
    assert again.returncode == 0, again.stderr
    assert top_again == [".tap-left-behind"]


@pytest.mark.spec("req-dev-multisession-volumes-one-image-3")
@pytest.mark.skipif(os.geteuid() == 0, reason="root deletes through a read-only directory")
def test_a_file_left_in_the_venv_still_stops_the_start(tmp_path: Path) -> None:
    manifest = _setup(tmp_path, stamp="a" * 64)
    held = _hold_a_file(tmp_path / "venv")
    try:
        result = _clear(tmp_path, manifest)
    finally:
        held.chmod(0o755)

    assert result.returncode != 0
    assert result.stdout == ""
    assert "TAP-ABORT: cache-clear:" in result.stderr.splitlines()[-1]
    assert "venv (" in result.stderr.splitlines()[-1]
    assert not (tmp_path / "cache" / ".tap-left-behind").exists()


@pytest.mark.spec("req-dev-multisession-volumes-one-image-3")
@pytest.mark.skipif(os.geteuid() == 0, reason="root writes into a read-only directory")
def test_a_cache_entry_that_cannot_even_be_moved_stops_the_start(tmp_path: Path) -> None:
    manifest = _setup(tmp_path, stamp="a" * 64)
    cache = tmp_path / "cache"
    cache.chmod(0o555)
    try:
        result = _clear(tmp_path, manifest)
    finally:
        cache.chmod(0o755)

    assert result.returncode != 0
    assert result.stdout == ""
    assert "TAP-ABORT: cache-clear:" in result.stderr.splitlines()[-1]
    # The entry it could not remove from a read-only cache is still where it was.
    assert (cache / "wheels").is_dir()
    assert not (cache / ".tap-left-behind").exists()


@pytest.mark.spec("req-dev-multisession-volumes-one-image-3")
def test_the_seed_treats_a_cache_holding_only_set_aside_entries_as_empty(tmp_path: Path) -> None:
    text = ENTRYPOINT.read_text(encoding="utf-8")
    match = re.search(r"^tap_cache_is_empty\(\) \{.*?^\}$", text, re.DOTALL | re.MULTILINE)
    assert match, "tap_cache_is_empty() not found in docker/entrypoint.sh"
    fn = tmp_path / "empty.sh"
    fn.write_text(match.group(0) + "\n", encoding="utf-8")

    def state(cache: Path) -> int:
        run = subprocess.run(["bash", "-c", 'source "$1"; tap_cache_is_empty "$2"', "_", str(fn), str(cache)], check=False)
        return run.returncode

    cache = tmp_path / "cache"
    cache.mkdir()
    assert state(cache) == 0
    (cache / ".tap-left-behind" / "abc123" / "sdists").mkdir(parents=True)
    assert state(cache) == 0
    # Any other entry is content: a dotfile, and a name that only resembles the set-aside directory.
    for name in (".tap-image-id", ".tap-left-behind\nx", "wheels-v8"):
        (cache / name).mkdir()
        assert state(cache) == 1, name
        (cache / name).rmdir()
    # A cache that cannot be listed is not an empty one.
    if os.geteuid() != 0:
        cache.chmod(0o300)
        try:
            assert state(cache) == 2
        finally:
            cache.chmod(0o755)
    assert state(tmp_path / "absent") == 2
    # A cache path that is a link is judged by what it points at.
    target = tmp_path / "target"
    target.mkdir()
    (tmp_path / "linked").symlink_to(target)
    assert state(tmp_path / "linked") == 0
    (target / "wheels-v8").mkdir()
    assert state(tmp_path / "linked") == 1
    # A listing that fails for a reason the mode bits do not show is the third state too: with a
    # find that reports failure and prints nothing, the answer is never "empty".
    refusing = tmp_path / "refusing"
    refusing.mkdir()
    (refusing / "find").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    (refusing / "find").chmod(0o755)
    refused = subprocess.run(
        ["bash", "-c", 'PATH="$3:$PATH"; source "$1"; tap_cache_is_empty "$2"', "_", str(fn), str(cache), str(refusing)],
        check=False,
    )
    assert refused.returncode == 2
    # The seed step asks this function, and stops the start on the third state.
    assert 'tap_cache_is_empty "${UV_CACHE_DIR}" || _tap_cache_state=$?' in text
    assert re.search(r'if \[\[ "\$\{_tap_cache_state\}" -eq 2 \]\]; then\n  emit_abort cache-clear [^\n]*\n  exit 1\n', text)
    assert 'ls -A "${UV_CACHE_DIR}"' not in text


@pytest.mark.spec("req-dev-multisession-volumes-one-image-3")
@pytest.mark.skipif(os.geteuid() == 0, reason="root deletes through a read-only directory")
def test_a_move_that_fails_ends_the_attempt_and_stops_the_start(tmp_path: Path) -> None:
    """Three entries are left; the second cannot be moved. The first stays set aside, the third is never tried."""
    manifest = _setup(tmp_path, stamp="a" * 64, cached=False)
    cache = tmp_path / "cache"
    held = [_hold_a_file(cache / name) for name in ("a-first", "b-second", "c-third")]
    # A stand-in mv that refuses one entry, as a label on a directory would.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    real_mv = shutil.which("mv")
    (bin_dir / "mv").write_text(
        f'#!/bin/sh\ncase "$2" in */b-second) echo "mv: refused" >&2; exit 1;; esac\nexec {real_mv} "$@"\n',
        encoding="utf-8",
    )
    (bin_dir / "mv").chmod(0o755)
    match = _FUNCTION.search(ENTRYPOINT.read_text(encoding="utf-8"))
    assert match
    fn = tmp_path / "fn.sh"
    fn.write_text('emit_abort() { echo "TAP-ABORT: $1: $2" >&2; }\n' + match.group(0) + "\n", encoding="utf-8")
    try:
        result = subprocess.run(
            ["bash", "-c", 'PATH="$5:$PATH"; source "$1"; tap_clear_if_other_image "$2" "$3" "$4"', "_",
             str(fn), str(manifest), str(cache), str(tmp_path / "venv"), str(bin_dir)],
            capture_output=True, text=True, check=False,
        )
        moved = [p.parent.name for p in cache.glob(".tap-left-behind/*/*") if p.is_dir()]
        moved_names = sorted(p.name for p in cache.glob(".tap-left-behind/*/*"))
        top = sorted(p.name for p in cache.iterdir())
    finally:
        for stuck in list(cache.glob(".tap-left-behind/*/*/sdists/editable")) + list(cache.glob("*/sdists/editable")):
            stuck.chmod(0o755)
    del held, moved

    assert result.returncode != 0
    assert result.stdout == ""
    assert "TAP-ABORT: cache-clear:" in result.stderr.splitlines()[-1]
    assert moved_names == ["a-first"]
    assert top == [".tap-left-behind", "b-second", "c-third"]


@pytest.mark.spec("req-dev-multisession-volumes-one-image-6")
def test_the_seed_is_copied_and_stamped_only_after_it_verifies() -> None:
    text = ENTRYPOINT.read_text(encoding="utf-8")
    verify = text.index("if python3 /usr/local/lib/tap/seed_manifest.py verify /opt/uv-cache-seed /opt/uv-cache-seed.manifest.json; then")
    refuse = text.index('emit_abort seed-verify "', verify)
    no_manifest = text.index("elif [[ -d /opt/uv-cache-seed ]]; then", refuse)
    end = text.index("fi  # not a product image", no_manifest)
    copy = 'cp -r /opt/uv-cache-seed/. "${UV_CACHE_DIR}/"'
    stamp = """printf '%s\\n' "${_tap_image_id}" > "${_tap_image_stamp}\""""
    # One copy and one stamp in the whole script, both in the branch where verification passed.
    assert text.count(copy) == 1 and verify < text.index(copy) < text.index(stamp) < refuse
    assert text.count(stamp) == 1
    # A seed that fails verification stops the start.
    assert re.search(r"emit_abort seed-verify [^\n]*\n\s*exit 1\n", text[refuse:no_manifest])
    # A seed with no manifest is reported and not copied.
    assert "cp " not in text[no_manifest:end]


@pytest.mark.spec("req-dev-multisession-volumes-one-image-7")
def test_one_service_mounts_the_uv_cache() -> None:
    """Every mention of the volume in a checked-in compose file, short form or long, is accounted for."""
    listed = subprocess.run(["git", "ls-files"], cwd=REPO_ROOT, capture_output=True, text=True, check=False)
    if listed.returncode == 0:
        names = [REPO_ROOT / line for line in listed.stdout.splitlines()]
    else:  # no git here (an sdist, a bare copy): the top-level files are the ones that exist
        names = sorted(REPO_ROOT.glob("*.y*ml"))
    composes = [p for p in names if re.fullmatch(r"(docker-)?compose[^/]*\.ya?ml", p.name) and p.is_file()]
    assert REPO_ROOT / "docker-compose.yml" in composes
    mentions = []
    for compose in composes:
        for line in compose.read_text(encoding="utf-8").splitlines():
            code = line.split("#", 1)[0]
            if "uv_cache" in code:
                mentions.append((str(compose.relative_to(REPO_ROOT)), code.strip()))
    assert sorted(mentions) == [
        ("docker-compose.yml", "- uv_cache:/home/nonroot/.cache/uv"),
        ("docker-compose.yml", "uv_cache:"),
    ]
