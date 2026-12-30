"""The boot profile's `ai` section (req-boot-ai-section): schema, settings-free reading, the ladder, the record."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from django.core.exceptions import ImproperlyConfigured

from tap_ai import bounds
from tap_ai.boot import BOUND_KEYS, bounds_from_section, read_ai_section
from tap_boot.orchestrator import _record_ai_bounds
from tap_boot.profile import BootProfile, BootProfileError, load_profile
from tap_boot.record import NullBootRecord

# Every record declares its identity (tap#1731); these tests are about another section.
_DEV_IDENTITY = {"grid_id": "environment", "secret_key": "environment"}

_DEV_BOUNDS = {"requests_per_window": 60, "window_seconds": 60, "concurrent_calls": 4, "statement_timeout_ms": 30000}
_REPO_BOOT = Path(__file__).resolve().parents[2] / "boot"


def _env(name: str) -> str:
    return f"TAP_BOOT_AI__BOUNDS__{name.upper()}"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in BOUND_KEYS:
        monkeypatch.delenv(_env(name), raising=False)


@pytest.fixture
def boot_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("tap_boot.profile.boot_dir", lambda: tmp_path)
    return tmp_path


def _write(boot_dir: Path, profile_id: str, ai: Any) -> None:
    data = {"version": 1, "identity": _DEV_IDENTITY, "install": {"offline": False}, "ai": ai, "population": {"steps": []}}
    (boot_dir / f"{profile_id}.boot.json").write_text(json.dumps(data))


def test_reader_names_are_the_bound_names() -> None:
    """The settings-free reader spells the names itself; they must be tap_ai.bounds' four."""
    assert BOUND_KEYS == bounds.BOUND_NAMES


@pytest.mark.spec("req-boot-ai-section-1")
def test_schema_accepts_the_bounds_and_profile_carries_them(boot_dir: Path) -> None:
    _write(boot_dir, "p", {"description": "why", "bounds": _DEV_BOUNDS})
    assert load_profile("p").ai == {"description": "why", "bounds": _DEV_BOUNDS}
    _write(boot_dir, "partial", {"bounds": {"concurrent_calls": 2}})
    assert load_profile("partial").ai == {"bounds": {"concurrent_calls": 2}}


@pytest.mark.spec("req-boot-ai-section-1")
@pytest.mark.parametrize(
    "ai",
    [
        {"bounds": {**_DEV_BOUNDS, "rows_per_result": 10}},  # retired bound (Q21b)
        {"bounds": {"bytes_per_response": 10}},  # retired bound (Q21c)
        {"bounds": {"concurrent_calls": 0}},  # not positive
        {"bounds": {"concurrent_calls": "4"}},  # not an integer
        {"bounds": {"concurrent_calls": 1.5}},
        {"bogus": 1},  # unknown key in the section
    ],
)
def test_schema_rejects_malformed_ai_section(boot_dir: Path, ai: dict[str, Any]) -> None:
    _write(boot_dir, "bad", ai)
    with pytest.raises(BootProfileError, match="schema validation"):
        load_profile("bad")


@pytest.mark.spec("req-boot-ai-section-2")
def test_read_ai_section_is_tolerant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("tap_ai.boot._profile_path", lambda pid: tmp_path / f"{pid}.boot.json")
    assert read_ai_section("") == {}
    with caplog.at_level("WARNING", logger="tap_ai.boot"):
        assert read_ai_section("absent") == {}
    assert any("does not exist" in r.getMessage() for r in caplog.records)
    (tmp_path / "broken.boot.json").write_text("{not json")
    assert read_ai_section("broken") == {}
    (tmp_path / "ok.boot.json").write_text(json.dumps({"version": 1, "ai": {"bounds": _DEV_BOUNDS}}))
    assert read_ai_section("ok") == {"bounds": _DEV_BOUNDS}


@pytest.mark.spec("req-boot-ai-section-3")
def test_profile_only(settings: Any) -> None:
    resolved = bounds_from_section({"bounds": _DEV_BOUNDS})
    assert resolved == {"bounds": _DEV_BOUNDS, "source": dict.fromkeys(BOUND_KEYS, "profile")}
    settings.TAP_AI_BOUNDS = resolved["bounds"]
    assert bounds.configured() == _DEV_BOUNDS and bounds.missing() == []


@pytest.mark.spec("req-boot-ai-section-3")
def test_env_overrides_profile_coerced_to_an_integer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(_env("concurrent_calls"), " 8 ")
    resolved = bounds_from_section({"bounds": _DEV_BOUNDS})
    assert resolved["bounds"] == {**_DEV_BOUNDS, "concurrent_calls": 8}
    assert resolved["source"]["concurrent_calls"] == "env" and resolved["source"]["window_seconds"] == "profile"
    # An environment value with no profile block at all is still a bound.
    assert bounds_from_section(None)["bounds"] == {"concurrent_calls": 8}


@pytest.mark.spec("req-boot-ai-section-3")
def test_empty_env_falls_through(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(_env("concurrent_calls"), "   ")
    resolved = bounds_from_section({"bounds": _DEV_BOUNDS})
    assert resolved["bounds"]["concurrent_calls"] == 4 and resolved["source"]["concurrent_calls"] == "profile"
    resolved = bounds_from_section(None)
    assert "concurrent_calls" not in resolved["bounds"] and resolved["source"]["concurrent_calls"] == "default"


@pytest.mark.spec("req-boot-ai-section-4")
def test_absent_is_unset_never_a_default(settings: Any) -> None:
    partial = {k: v for k, v in _DEV_BOUNDS.items() if k != "statement_timeout_ms"}
    resolved = bounds_from_section({"bounds": partial})
    assert "statement_timeout_ms" not in resolved["bounds"]
    assert resolved["source"]["statement_timeout_ms"] == "default"
    settings.TAP_AI_BOUNDS = resolved["bounds"]
    assert bounds.missing() == ["statement_timeout_ms"]


@pytest.mark.spec("req-boot-ai-section-4")
@pytest.mark.parametrize(
    ("env_value", "profile"),
    [
        ("sixty", None),  # an env value that is not an integer stays a string
        ("0", None),  # an integer that is not positive
        (None, {"bounds": {"concurrent_calls": "4"}}),  # a profile string, past a schema that was skipped
        (None, {"bounds": {"rows_per_result": 10}}),  # a retired bound in the profile
    ],
)
def test_bad_value_is_kept_and_refused_loudly(
    monkeypatch: pytest.MonkeyPatch, settings: Any, env_value: str | None, profile: dict[str, Any] | None
) -> None:
    if env_value is not None:
        monkeypatch.setenv(_env("concurrent_calls"), env_value)
    resolved = bounds_from_section(profile)
    assert resolved["bounds"], "a bad value must not be dropped"
    settings.TAP_AI_BOUNDS = resolved["bounds"]
    with pytest.raises(ImproperlyConfigured):
        bounds.configured()


@pytest.mark.spec("req-boot-ai-section-5")
def test_resolved_bounds_recorded_with_provenance(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(_env("window_seconds"), "120")
    recorded: list[tuple[str, str, Any, str]] = []

    class Rec(NullBootRecord):
        def record_variable(self, section: str, key: str, value: Any, source: str) -> None:
            recorded.append((section, key, value, source))

    profile = BootProfile(
        profile_id="t", version=1, description="", on_failure="abort", steps=(), ai={"bounds": {"concurrent_calls": 4}}
    )
    _record_ai_bounds(profile, Rec())
    assert sorted(recorded) == [
        ("ai", "bounds__concurrent_calls", 4, "profile"),
        ("ai", "bounds__window_seconds", 120, "env"),
    ]
    recorded.clear()
    monkeypatch.delenv(_env("window_seconds"))
    _record_ai_bounds(None, Rec())
    assert recorded == []


@pytest.mark.spec("req-boot-ai-section-6")
def test_only_the_dev_agent_record_declares_bounds() -> None:
    """Owner ruling 2026-12-07 (mcp Q20c/d): the dev values, in core_dev_agent only for now."""
    records = sorted(p for p in _REPO_BOOT.glob("*.boot.json") if "__" not in p.stem)
    assert records, "vacuous: no committed boot records found"
    declaring = {p.stem.removesuffix(".boot"): json.loads(p.read_text()).get("ai") for p in records}
    declaring = {name: ai for name, ai in declaring.items() if ai is not None}
    assert list(declaring) == ["core_dev_agent"]
    assert declaring["core_dev_agent"]["bounds"] == _DEV_BOUNDS


@pytest.mark.spec("req-boot-ai-section-3")
def test_an_oversized_env_value_is_kept_raw_and_refused(monkeypatch: pytest.MonkeyPatch, settings: Any) -> None:
    """Past Python's int-digit limit, int() raises; the reader keeps the raw string, so settings still load."""
    monkeypatch.setenv(_env("concurrent_calls"), "9" * 5000)
    resolved = bounds_from_section({"bounds": _DEV_BOUNDS})
    assert isinstance(resolved["bounds"]["concurrent_calls"], str)
    settings.TAP_AI_BOUNDS = resolved["bounds"]
    with pytest.raises(ImproperlyConfigured):
        bounds.configured()


@pytest.mark.spec("req-boot-ai-section-3")
def test_an_integral_float_from_the_profile_is_accepted(settings: Any) -> None:
    """JSON Schema's integer accepts 4.0, so configured() must too: boot validation and runtime agree."""
    settings.TAP_AI_BOUNDS = {**_DEV_BOUNDS, "concurrent_calls": 4.0}
    assert bounds.configured()["concurrent_calls"] == 4
    settings.TAP_AI_BOUNDS = {**_DEV_BOUNDS, "concurrent_calls": 4.5}
    with pytest.raises(ImproperlyConfigured):
        bounds.configured()


@pytest.mark.spec("req-boot-ai-section-3")
def test_a_non_object_bounds_block_stays_visible(monkeypatch: pytest.MonkeyPatch, settings: Any) -> None:
    """#1834 review: a present ai.bounds that is not an object is refused, and env overrides cannot hide it."""
    for name in BOUND_KEYS:
        monkeypatch.setenv(_env(name), "5")
    resolved = bounds_from_section({"bounds": [1, 2]})
    assert resolved["bounds"] == {"ai.bounds": [1, 2]}
    settings.TAP_AI_BOUNDS = resolved["bounds"]
    with pytest.raises(ImproperlyConfigured, match="ai.bounds"):
        bounds.configured()


@pytest.mark.spec("req-boot-ai-section-3")
def test_a_null_bounds_block_stays_visible(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1834 review: an explicit ai.bounds: null is a present non-object block, refused, not read as absent."""
    for name in BOUND_KEYS:
        monkeypatch.setenv(_env(name), "5")
    assert bounds_from_section({"bounds": None})["bounds"] == {"ai.bounds": None}
