"""tap.compat_floor — one floor, and the plugin release lane's refusal of a plugin below it."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from tap.compat_floor import COMPAT_FLOOR, FloorError, lower_bound, main, read_wheel_requires_tap, requires_tap_problem

FLOOR = pytest.mark.spec("req-tap-plugin-extdev-compat-floor-4")


def _wheel(tmp_path: Path, requires_tap: str | None, *, slug: str = "p") -> Path:
    body = f'manifest_version = "0"\nplugin_version = "0.6.0"\nslug = "{slug}"\nname = "P"\n'
    if requires_tap is not None:
        body += f'requires_tap = "{requires_tap}"\n'
    wheel = tmp_path / f"{slug}_tap-0.6.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr(f"tap_plugin/{slug}/tap-plugin.toml", body)
    return wheel


def test_the_floor_is_the_reset_release() -> None:
    assert COMPAT_FLOOR == "0.6.0"


@pytest.mark.spec("req-boot-release-tagged-last-6")
def test_a_release_candidate_does_not_move_the_floor_and_is_a_floor_as_written() -> None:
    """The compatibility floor is a release (tap#2202): a candidate of a breaking release is cut with
    the floor where it was, and a plugin's floor on a candidate keeps the tag's spelling."""
    assert COMPAT_FLOOR == "0.6.0"
    assert lower_bound(">=0.10.0-rc.1") == "0.10.0-rc.1"
    assert lower_bound(">=0.10.0-rc.1,<0.11") == "0.10.0-rc.1"
    assert requires_tap_problem(">=0.10.0-rc.1") is None


@FLOOR
@pytest.mark.parametrize("requires_tap", [f">={COMPAT_FLOOR}", ">=0.6.2,<0.7", "~=0.6", "==0.7.0"])
def test_a_floor_at_or_above_is_accepted(requires_tap: str) -> None:
    assert requires_tap_problem(requires_tap) is None


@FLOOR
@pytest.mark.parametrize(
    ("requires_tap", "says"),
    [
        (None, "declares no requires_tap"),
        (">=0.5.1", "below TAP's compatibility floor"),
        (">=0.6.0rc1", "below TAP's compatibility floor"),
        ("<0.7", "no lower bound"),
        (">=0.6,>=0.7", "more than one lower bound"),
        ("not a range", "invalid requires_tap specifier"),
    ],
)
def test_what_is_refused_and_why(requires_tap: str | None, says: str) -> None:
    problem = requires_tap_problem(requires_tap)
    assert problem is not None and says in problem


@FLOOR
@pytest.mark.parametrize(
    ("requires_tap", "floor"), [("~=0.6", "0.6.0"), (">=0.7", "0.7.0"), (">=0.6.2,<0.7", "0.6.2"), (">=1", "1.0.0")]
)
def test_a_short_floor_is_spelled_as_its_release_tag(requires_tap: str, floor: str) -> None:
    """A ``~=0.6`` floor names release v0.6.0, the tag plugin CI resolves (PR# 1409 - tap review)."""
    assert lower_bound(requires_tap) == floor


def test_lower_bound_refuses_a_malformed_range() -> None:
    with pytest.raises(FloorError):
        lower_bound("=>0.6")


@FLOOR
def test_the_release_lane_reads_the_manifest_the_wheel_ships(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "good").mkdir()
    good = _wheel(tmp_path / "good", f">={COMPAT_FLOOR}")
    assert read_wheel_requires_tap(good, "p") == f">={COMPAT_FLOOR}"
    assert main(["--wheel", str(good), "--slug", "p"]) == 0

    (tmp_path / "old").mkdir()
    old = _wheel(tmp_path / "old", ">=0.5.0")
    assert main(["--wheel", str(old), "--slug", "p"]) == 1
    assert f"below TAP's compatibility floor {COMPAT_FLOOR}" in capsys.readouterr().err

    (tmp_path / "none").mkdir()
    missing = _wheel(tmp_path / "none", None)
    assert main(["--wheel", str(missing), "--slug", "p"]) == 1
    assert "declares no requires_tap" in capsys.readouterr().err


def test_a_wheel_without_the_slug_s_manifest_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    wheel = _wheel(tmp_path, f">={COMPAT_FLOOR}", slug="other")
    assert main(["--wheel", str(wheel), "--slug", "p"]) == 1
    assert "carries no tap_plugin/p/tap-plugin.toml" in capsys.readouterr().err
