"""Durable boot record (req-boot-obs-record, spec-tap-boot-observability.md).

Fresh-test-DB integration tests around `BootRecord`: written every run (success
AND abort), incremental/abort-safe, schema-described, never load-bearing.
`run_boot` is driven directly with an explicit scratch `base_dir` — the test
runner's normal boots stay record-free via `maybe_boot_record`'s TAP_TEST_MODE
carve, which is also pinned here.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from tap_boot.orchestrator import BootError, run_boot
from tap_boot.profile import BootProfile, FireCollectorStep
from tap_boot.record import BootRecord, NullBootRecord, maybe_boot_record

_SCHEMA_PATH = Path(__file__).resolve().parent.parent / "schemas" / "boot-record.schema.json"
_TEST_COLLECTOR = "grid_fixtures:canary"


def _profile(*steps, on_failure="abort") -> BootProfile:
    return BootProfile(profile_id="test", version=1, description="test", on_failure=on_failure, steps=tuple(steps))


class _FakeJob:
    def __init__(
        self, status: str = "SUCCESSFUL", summary: str = "ok", self_test: dict[str, Any] | None = None
    ) -> None:
        self.status = status
        self.summary = summary
        self.self_test = self_test or {}
        self.entity_id = None


def _validate(record: BootRecord) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(record.path.read_text())
    jsonschema.validate(data, json.loads(_SCHEMA_PATH.read_text()))
    return data


@pytest.mark.django_db
@pytest.mark.spec("req-boot-phases-6")  # the plugin_data phase sits directly after posture
@pytest.mark.spec("req-boot-phases-7")  # and the files phase directly after it
@pytest.mark.spec("req-boot-phases-8")  # and the spine-columns phase after files, before auth
def test_success_run_writes_validating_record(tmp_path, monkeypatch):
    def fake_fire(collector, **kwargs):
        return True, _FakeJob(summary="collected 3 nodes")

    monkeypatch.setattr("tap_cares.services.fire_collector_and_await", fake_fire)
    record = BootRecord("test", base_dir=tmp_path)
    run_boot(_profile(FireCollectorStep(key=_TEST_COLLECTOR, enabled=True)), record=record)

    data = _validate(record)  # req-boot-obs-record-4: the schema describes reality
    assert data["outcome"] == "ok"
    assert data["profile"] == "test"
    assert data["finished_at"] is not None
    assert [p["phase"] for p in data["phases"]] == [
        "posture",
        "plugin_data",
        "files",
        "spine_columns",
        "auth",
        "flip_cutover",
        "grid_infra",
        "core_vocabulary",
        "population",
        "web",
    ]
    assert all(p["status"] == "ok" for p in data["phases"])
    # Preflight entry then the fire entry, in execution order.
    assert [(s["type"], s["status"]) for s in data["steps"]] == [("preflight", "ok"), ("fire-collector", "ok")]
    # The variable resolution is recorded with provenance (req-boot-obs-record-3).
    assert {"section": "population", "key": "collector_preflight", "value": True, "source": "default"} in data[
        "variables"
    ]
    # The latest pointer carries the same run (req-boot-obs-record: stable pointer).
    latest = json.loads((tmp_path / "logs" / "boot" / "latest.boot-record.json").read_text())
    assert latest["run_id"] == data["run_id"]


@pytest.mark.django_db
def test_aborted_run_still_leaves_the_record(tmp_path, monkeypatch):
    failing = {"checks": [{"code": "API_REACHABLE", "status": "fail", "message": "status=401"}]}

    def fake_fire(collector, **kwargs):
        return False, _FakeJob(status="FAILED", summary="auth failed", self_test=failing)

    monkeypatch.setattr("tap_cares.services.fire_collector_and_await", fake_fire)
    record = BootRecord("test", base_dir=tmp_path)
    with pytest.raises(BootError):
        run_boot(_profile(FireCollectorStep(key=_TEST_COLLECTOR, enabled=True)), record=record)

    data = _validate(record)  # req-boot-obs-record-1/-2: abort leaves the evidence
    assert data["outcome"] == "aborted"
    assert data["abort"]["domain"] == "boot"
    assert data["abort"]["failed_step"] == "preflight"
    assert data["abort"]["failing_checks"][0]["code"] == "API_REACHABLE"
    population = [p for p in data["phases"] if p["phase"] == "population"][0]
    assert population["status"] == "failed"
    assert data["steps"][-1]["failing_checks"][0]["message"] == "status=401"


@pytest.mark.django_db
def test_record_write_failure_never_breaks_boot(tmp_path):
    # base_dir under a FILE ⇒ every mkdir/write fails; the record disables itself
    # and boot proceeds — observability must never take the standup down.
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("occupied")
    record = BootRecord("test", base_dir=blocker)
    record.record_step({"type": "preflight", "status": "ok"})
    with record.phase("auth"):
        pass
    record.finish_ok()  # no raise, nothing written
    assert not record.path.exists()


def test_maybe_boot_record_is_null_under_test_mode(settings):
    # The test runner's repeated boots must not litter the worktree's logs/boot/.
    settings.TAP_TEST_MODE = True
    assert isinstance(maybe_boot_record("x"), NullBootRecord)
    assert not isinstance(maybe_boot_record("x"), BootRecord)


def test_the_record_is_readable_by_the_developer_not_only_the_container(tmp_path):
    """A record written by the container's uid stays readable from the host (regscale, 2026-11-28)."""
    import stat

    record = BootRecord("test", base_dir=tmp_path)
    record.record_step({"type": "preflight", "status": "ok"})
    record.finish_ok()
    for path in (record.path, tmp_path / "logs" / "boot" / "latest.boot-record.json"):
        assert stat.S_IMODE(path.stat().st_mode) == 0o644, path


@pytest.mark.spec("req-tap-aws-runtime-8")
def test_the_record_names_its_half_and_launch(tmp_path, monkeypatch):
    launch = tmp_path / "launch"
    launch.write_text("launch-7\n")
    monkeypatch.setattr("tap.serving.QUEUE_LAUNCH_FILE", str(launch))
    record = BootRecord("test", base_dir=tmp_path, collections="defer")
    record.finish_ok()
    data = _validate(record)
    assert (data["collections"], data["launch_id"]) == ("defer", "launch-7")


@pytest.fixture
def staged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A queue tmpfs for this launch, under tmp_path."""
    run = tmp_path / "run"
    run.mkdir()
    (run / "launch").write_text("L\n")
    monkeypatch.setattr("tap.serving.QUEUE_LAUNCH_FILE", str(run / "launch"))
    monkeypatch.setattr("tap.serving.QUEUE_FIRST_HALF_FILE", str(run / "first-half"))
    monkeypatch.setattr("tap.serving.QUEUE_SPLIT_BOOT_LOCK_FILE", str(run / "split-boot.lock"))
    monkeypatch.setattr("django.conf.settings.TAP_TEST_MODE", False)
    monkeypatch.setattr("django.conf.settings.BASE_DIR", tmp_path)
    return run


@pytest.mark.spec("req-tap-aws-runtime-8")
def test_the_second_half_reads_exactly_the_run_this_launch_named(staged, tmp_path):
    """Q78a, Issue# 1593 - tap: an `only` run names nothing, so its failure never hides the first half."""
    from tap_boot.record import first_half_record, maybe_boot_record

    assert first_half_record() is None
    defer = maybe_boot_record("test", collections="defer")
    assert isinstance(defer, BootRecord)
    defer.finish_ok()
    found = first_half_record()
    assert found is not None and (found["run_id"], found["outcome"], found["launch_id"]) == (defer.run_id, "ok", "L")
    maybe_boot_record("test", collections="only").finish_aborted("collections", "stage 3 not confirmed")
    retry = first_half_record()
    assert retry is not None and retry["run_id"] == defer.run_id
    assert "superseded_by" not in retry, "an only run is not a first-half attempt"


@pytest.mark.spec("req-tap-aws-runtime-8")
def test_a_later_first_half_whose_record_never_got_written_displaces_the_earlier_success(staged, tmp_path):
    from tap_boot.record import BootRecordUnwritable, first_half_record, maybe_boot_record

    maybe_boot_record("test", collections="defer").finish_ok()
    boot_dir = tmp_path / "logs" / "boot"
    saved = tmp_path / "logs" / "boot.saved"
    boot_dir.rename(saved)
    boot_dir.write_text("")  # a file where the directory was: the next first half cannot write its record
    try:
        with pytest.raises(BootRecordUnwritable):
            maybe_boot_record("test", collections="defer")
    finally:
        boot_dir.unlink()
        saved.rename(boot_dir)
    assert first_half_record() is None, "the earlier success must not stand"


def test_an_unreadable_first_half_record_is_no_first_half(staged, tmp_path):
    from tap_boot.record import first_half_record, maybe_boot_record

    defer = maybe_boot_record("test", collections="defer")
    assert isinstance(defer, BootRecord)
    defer.finish_ok()
    defer.path.write_text("{not json")
    assert first_half_record() is None


def test_a_first_half_record_that_cannot_be_written_stops_the_boot(tmp_path):
    from tap_boot.record import BootRecordUnwritable

    blocker = tmp_path / "file"
    blocker.write_text("")  # logs/boot cannot be created under a regular file
    with pytest.raises(BootRecordUnwritable):
        BootRecord("test", base_dir=blocker, collections="defer", required=True)


def test_outside_a_staged_container_the_launch_is_null(tmp_path, monkeypatch):
    monkeypatch.setattr("tap.serving.QUEUE_LAUNCH_FILE", str(tmp_path / "absent"))
    record = BootRecord("test", base_dir=tmp_path)
    assert _validate(record)["launch_id"] is None


@pytest.mark.spec("req-tap-aws-runtime-8")
def test_a_failed_marker_update_leaves_no_first_half_named(staged, tmp_path, monkeypatch):
    from tap_boot.record import BootRecordUnwritable, first_half_record, maybe_boot_record

    maybe_boot_record("test", collections="defer").finish_ok()

    def no_tempfile(*args, **kwargs):
        raise OSError("tmpfs full")

    monkeypatch.setattr("tap_boot.record.tempfile.mkstemp", no_tempfile)
    with pytest.raises(BootRecordUnwritable):
        maybe_boot_record("test", collections="defer")
    assert first_half_record() is None, "the earlier success must not stay named"


def test_the_run_file_is_written_last(tmp_path, monkeypatch):
    """`--collections only` reads the per-run file, so it must not show an outcome whose writes failed."""
    import os

    record = BootRecord("test", base_dir=tmp_path, collections="defer", required=True)
    order: list[str] = []
    real_replace = os.replace

    def spy(src: str, dst: str) -> None:
        order.append(Path(dst).name)
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", spy)
    record.finish_ok()
    assert order == ["latest.boot-record.json", record.path.name]


def test_an_ordinary_boot_keeps_its_own_record_when_latest_cannot_be_written(tmp_path):
    """Issue# 1596 - tap: only the required first-half record writes `latest` first."""
    latest = tmp_path / "logs" / "boot" / "latest.boot-record.json"
    latest.mkdir(parents=True)  # a directory where `latest` goes: replacing it fails, even as root
    record = BootRecord("test", base_dir=tmp_path)
    assert json.loads(record.path.read_text())["outcome"] == "running"


@pytest.mark.spec("req-tap-aws-runtime-8")
def test_a_later_first_half_attempt_displaces_the_named_success_even_when_the_marker_stays(staged, tmp_path, monkeypatch):
    """Issue# 1596 - tap: a defer attempt whose marker clear failed still stops --collections only."""
    from django.core.management import call_command
    from django.core.management.base import CommandError

    from tap_boot.record import BootRecordUnwritable, first_half_record, maybe_boot_record

    earlier = maybe_boot_record("test", collections="defer")
    assert isinstance(earlier, BootRecord)
    earlier.finish_ok()

    def unclearable() -> None:
        raise BootRecordUnwritable("cannot clear this launch's first half: read-only file system")

    monkeypatch.setattr("tap_boot.management.commands.boot.clear_first_half", unclearable)
    with pytest.raises(CommandError, match="read-only"):
        call_command("boot", "--profile", "test", "--collections", "defer")
    found = first_half_record()
    assert found is not None and found["run_id"] == earlier.run_id, "the marker still names the earlier run"
    assert found.get("superseded_by"), "but the failed attempt's record displaces it"


def test_a_first_half_from_another_launch_does_not_displace_this_ones(staged, tmp_path):
    from tap_boot.record import first_half_record, maybe_boot_record

    maybe_boot_record("test", collections="defer").finish_ok()
    (staged / "launch").write_text("M\n")
    other = BootRecord("test", collections="run")  # a newer run, but of another launch
    other.finish_ok()
    (staged / "launch").write_text("L\n")
    found = first_half_record()
    assert found is not None and "superseded_by" not in found


@pytest.mark.spec("req-tap-aws-runtime-8")
def test_the_two_halves_never_overlap(staged):
    """Issue# 1596 - tap: a second defer or only boot refuses while one holds the launch's lock."""
    from django.core.management import call_command
    from django.core.management.base import CommandError

    from tap_boot.record import split_boot_lock

    with split_boot_lock():
        for mode in ("defer", "only"):
            with pytest.raises(CommandError, match="another boot --collections defer or only is running"):
                call_command("boot", "--profile", "test", "--collections", mode)
    with split_boot_lock():
        pass  # released when the holder finishes


@pytest.mark.spec("req-tap-aws-runtime-8")
def test_a_defer_attempt_forgets_the_first_half_even_when_it_fails_before_any_record(staged, monkeypatch):
    from django.core.management import call_command
    from django.core.management.base import CommandError

    marker = staged / "first-half"
    marker.write_text("0190a8a2-0000-7000-8000-000000000001")
    monkeypatch.delenv("TAP_BOOT_PROFILE", raising=False)
    with pytest.raises(CommandError, match="A boot profile is required"):
        call_command("boot", "--collections", "defer")
    assert not marker.exists()


def test_a_resolve_only_check_never_touches_the_first_half(staged, monkeypatch):
    from django.core.management import call_command
    from django.core.management.base import CommandError

    marker = staged / "first-half"
    marker.write_text("0190a8a2-0000-7000-8000-000000000001")
    with pytest.raises(CommandError):
        call_command("boot", "--profile", "no-such-profile", "--collections", "defer", "--check")
    assert marker.read_text() == "0190a8a2-0000-7000-8000-000000000001"
