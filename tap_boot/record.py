"""Durable per-run boot record (req-boot-obs-record).

Every `manage.py boot` run writes one machine-legible JSON document describing
what happened — success or abort — under the instance's visible runtime-log dir
(`logs/boot/`, gitignored; worktree-visible in dev). The record, not terminal
scrollback, is the post-hoc evidence: the `/diagnose-failed-session-spawn`
skill, the spawn presenter, and integrated AI assistants read it instead of
re-running boot.

Write discipline:

- **Incremental + atomic.** The document is rewritten (temp file + `os.replace`)
  at every phase/step boundary, so a killed or aborted boot still leaves the
  record through its last completed boundary (req-boot-obs-record-2).
- **Never load-bearing.** A record-write failure must not take the standup down:
  the first `OSError` logs a WARNING and disables further writes for the run.
- **Secret-free.** The record carries values-with-provenance for boot variables
  and self-test check payloads only; secrets never enter it
  (req-boot-obs-record-5 — the check payloads are redaction-safe by the
  collector contract, req-tap-cares-collector-self-test-13).

The document shape is described by `tap_boot/schemas/boot-record.schema.json`
(spec-tap-json-files.md). Spec: specs/spec-tap-boot-observability.md.
"""

from __future__ import annotations

import fcntl
import json
import logging
import os
import re
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

__all__ = [
    "BootRecord",
    "BootRecordUnwritable",
    "NullBootRecord",
    "SplitBootBusy",
    "clear_first_half",
    "first_half_record",
    "maybe_boot_record",
    "record_failed_first_half",
    "split_boot_lock",
]

RECORD_VERSION = 1
LATEST_BASENAME = "latest.boot-record.json"


def _now() -> str:
    return datetime.now(UTC).isoformat()


class NullBootRecord:
    """No-op stand-in so orchestration code never branches on record presence.

    Used when no record is wanted (the test runner's repeated in-process boots
    would litter the worktree; tests that assert on the record pass a real
    `BootRecord` with a scratch `base_dir`).
    """

    def record_variable(self, section: str, key: str, value: Any, source: str) -> None:
        return

    def record_step(self, entry: dict[str, Any]) -> None:
        return

    @contextmanager
    def phase(self, name: str) -> Iterator[None]:
        yield

    def finish_ok(self) -> None:
        return

    def finish_aborted(self, domain: str, reason: str, *, data: dict[str, Any] | None = None) -> None:
        return


class BootRecordUnwritable(RuntimeError):
    """A required record (the first half of a split boot) could not be written."""


class BootRecord(NullBootRecord):
    """Incremental writer for one boot run's record (req-boot-obs-record-1/-2)."""

    def __init__(
        self,
        profile_id: str | None,
        *,
        base_dir: Path | str | None = None,
        collections: str | None = None,
        required: bool = False,
        run_id: str | None = None,
    ) -> None:
        from django.conf import settings

        from tap_cares.queue_stages import current_launch_id

        self.run_id = run_id or str(uuid.uuid7())
        base = Path(base_dir) if base_dir is not None else Path(settings.BASE_DIR)
        self._dir = base / "logs" / "boot"
        self.path = self._dir / f"{self.run_id}.boot-record.json"
        self._latest = self._dir / LATEST_BASENAME
        self._broken = False
        # The first half of a split boot is what `--collections only` trusts, so its record is
        # load-bearing: a write failure stops that boot instead of disabling the record (Q78a).
        self._required = required
        self._data: dict[str, Any] = {
            "record_version": RECORD_VERSION,
            "run_id": self.run_id,
            "grid_id": getattr(settings, "TAP_GRID_ID", "") or "",
            "profile": profile_id,
            # Which half of a split boot this was (`boot --collections`), and the container launch it
            # ran in: `--collections only` requires an `ok` defer record from this launch (Issue# 1593 - tap).
            "collections": collections,
            "launch_id": current_launch_id(),
            "started_at": _now(),
            "finished_at": None,
            "outcome": "running",
            "abort": None,
            "variables": [],
            "phases": [],
            "steps": [],
        }
        self._flush()

    def record_variable(self, section: str, key: str, value: Any, source: str) -> None:
        """One resolved boot variable with provenance (req-boot-obs-record-3)."""
        self._data["variables"].append({"section": section, "key": key, "value": value, "source": source})
        self._flush()

    def record_step(self, entry: dict[str, Any]) -> None:
        """One population/preflight step outcome, appended in execution order."""
        self._data["steps"].append(entry)
        self._flush()

    @contextmanager
    def phase(self, name: str) -> Iterator[None]:
        """Bracket one boot phase; a raising phase is finalized as failed."""
        entry: dict[str, Any] = {"phase": name, "status": "running", "started_at": _now(), "finished_at": None}
        self._data["phases"].append(entry)
        self._flush()
        try:
            yield
        except BaseException:
            entry["status"] = "failed"
            entry["finished_at"] = _now()
            self._flush()
            raise
        entry["status"] = "ok"
        entry["finished_at"] = _now()
        self._flush()

    def finish_ok(self) -> None:
        self._data["outcome"] = "ok"
        self._data["finished_at"] = _now()
        self._flush()

    def finish_aborted(self, domain: str, reason: str, *, data: dict[str, Any] | None = None) -> None:
        self._data["outcome"] = "aborted"
        self._data["finished_at"] = _now()
        self._data["abort"] = {"domain": domain, "reason": reason, **(data or {})}
        self._flush()

    def _flush(self) -> None:
        """Atomically rewrite the per-run file and the `latest` pointer.

        Two independent atomic replaces (temp file + `os.replace` in the same
        directory, so the rename never crosses a filesystem boundary). Failure
        disables the record for the rest of the run — observability must never
        take the standup down.
        """
        if self._broken:
            return
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(self._data, indent=2, default=str)
            # A required record (a first half) writes its per-run file last: `--collections only`
            # reads it, so it shows an outcome only once every write of that outcome succeeded.
            # Any other record writes it first, so a failed `latest` never costs the run its own
            # record (Issue# 1596 - tap).
            targets = (self._latest, self.path) if self._required else (self.path, self._latest)
            for target in targets:
                fd, tmp_name = tempfile.mkstemp(dir=self._dir, suffix=".tmp")
                try:
                    with os.fdopen(fd, "w") as fh:
                        fh.write(payload)
                    # mkstemp makes the file 0600, so the container's uid alone could read it and the
                    # developer opening their own worktree's record was refused. The record holds the
                    # boot's outcome and scrubbed check messages, never a secret value.
                    os.chmod(tmp_name, 0o644)  # NOSONAR (S2612) — readable by its developer; holds no secret value
                    os.replace(tmp_name, target)
                except BaseException:
                    Path(tmp_name).unlink(missing_ok=True)
                    raise
        except OSError as exc:
            if self._required:
                raise BootRecordUnwritable(f"the boot record {self.path} cannot be written: {exc}") from exc
            self._broken = True
            logger.warning("[cbe0] boot record disabled for this run: cannot write %s", self.path, exc_info=True)


_RUN_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def clear_first_half() -> None:
    """Forget this launch's first half: a defer attempt starts here, so whatever happens next, an
    earlier success can no longer satisfy `--collections only` (Q78a). A failure stops the boot."""
    from tap import serving

    marker = Path(serving.QUEUE_FIRST_HALF_FILE)
    if not marker.parent.is_dir():
        return
    try:
        marker.unlink(missing_ok=True)
    except OSError as exc:
        raise BootRecordUnwritable(f"cannot clear this launch's first half in {marker}: {exc}") from exc


def mark_first_half(run_id: str) -> None:
    """Name ``run_id`` as this launch's first half, before its record exists (Q78a).

    Outside a staged container (no queue tmpfs) there is no launch to bind, and `--collections
    only` refuses anyway, so nothing is written. Inside one, a failed write stops the boot."""
    from tap import serving

    marker = Path(serving.QUEUE_FIRST_HALF_FILE)
    if not marker.parent.is_dir():
        return
    clear_first_half()  # a failed write below must not leave the previous first half named
    try:
        fd, tmp = tempfile.mkstemp(dir=marker.parent, prefix=".first-half.", suffix=".tmp")
        with os.fdopen(fd, "w") as fh:
            fh.write(run_id)
        os.replace(tmp, marker)
    except OSError as exc:
        raise BootRecordUnwritable(f"cannot name this launch's first half in {marker}: {exc}") from exc


#: The `boot --collections` modes that attempt a first half: a newer one of these in this launch
#: displaces the named first half, so `--collections only` refuses (Issue# 1596 - tap).
_FIRST_HALF_ATTEMPTS = ("defer", "run")


def first_half_record(base_dir: Path | str | None = None) -> dict[str, Any] | None:
    """The record of the run this launch named as its first half, or None if none was named or its
    record is missing or unreadable. What `boot --collections only` checks (Q78a).

    The name sits on the queue tmpfs, which a restart empties, and is written before the record:
    so a first half whose record never got written still displaces an earlier success, and an
    `only` run, which names nothing, never displaces the first half its retry needs.

    When this launch has a `defer` or `run` record newer than the named run, the returned record
    carries its run id as ``superseded_by``: a later attempt whose marker could not be cleared
    still displaces the earlier success (Issue# 1596 - tap)."""
    from django.conf import settings

    from tap import serving

    try:
        run_id = Path(serving.QUEUE_FIRST_HALF_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not _RUN_ID.match(run_id):
        return None
    base = Path(base_dir) if base_dir is not None else Path(settings.BASE_DIR)
    try:
        doc = json.loads((base / "logs" / "boot" / f"{run_id}.boot-record.json").read_text(encoding="utf-8"))
    except OSError, ValueError:
        return None
    if not isinstance(doc, dict) or doc.get("run_id") != run_id:
        return None
    newer = _newer_first_half_attempt(base / "logs" / "boot", run_id, doc.get("launch_id"))
    if newer is not None:
        doc["superseded_by"] = newer
    return doc


def _newer_first_half_attempt(record_dir: Path, run_id: str, launch_id: Any) -> str | None:
    """The run id of a `defer` or `run` record of ``launch_id`` started after ``run_id``, or None.

    Run ids are uuid7, so a later run sorts after an earlier one. A record that cannot be read is
    counted as newer: it may be the attempt that displaced the first half."""
    if launch_id is None:
        return None
    for path in sorted(record_dir.glob("*.boot-record.json"), reverse=True):
        candidate = path.name.removesuffix(".boot-record.json")
        if not _RUN_ID.match(candidate):
            continue
        if candidate <= run_id:
            break
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except OSError, ValueError:
            return candidate
        if isinstance(doc, dict) and doc.get("launch_id") == launch_id and doc.get("collections") in _FIRST_HALF_ATTEMPTS:
            return candidate
    return None


class SplitBootBusy(RuntimeError):
    """Another `defer` or `only` boot holds this launch's split-boot lock."""


@contextmanager
def split_boot_lock() -> Iterator[None]:
    """Hold this launch's split-boot lock for a `defer` or `only` boot (Issue# 1596 - tap).

    The two halves must not overlap: a first half starting while a second half runs would clear
    and rename the first half that second half already checked. A second boot refuses at once
    rather than waiting. Outside a staged container (no queue tmpfs) there is nothing to bind and
    nothing is locked."""
    from tap import serving

    lock = Path(serving.QUEUE_SPLIT_BOOT_LOCK_FILE)
    if not lock.parent.is_dir():
        yield
        return
    try:
        fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as exc:
        raise BootRecordUnwritable(f"cannot open this launch's split-boot lock {lock}: {exc}") from exc
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise SplitBootBusy(
                f"another boot --collections defer or only is running in this launch (it holds {lock})"
            ) from exc
        yield
    finally:
        os.close(fd)  # closing the descriptor releases the lock


def record_failed_first_half(profile_id: str | None, reason: str) -> None:
    """Record a `defer` attempt that stopped before it could name itself (Issue# 1596 - tap).

    Its record is newer than any first half named earlier in this launch, so `--collections only`
    refuses even when the marker naming that earlier success could not be cleared. If the record
    cannot be written either, the attempt goes unrecorded; that is logged."""
    from django.conf import settings

    if getattr(settings, "TAP_TEST_MODE", False):
        return
    record = BootRecord(profile_id, collections="defer")
    record.finish_aborted("boot", reason)
    if not record.path.exists():
        logger.error(
            "[97a3] boot: the failed first half could not be recorded either; an earlier first half may still be named"
        )


def maybe_boot_record(profile_id: str | None, *, collections: str | None = None) -> BootRecord | NullBootRecord:
    """A real record in normal operation; a no-op one under the test runner.

    The test suite drives `run_boot` directly and repeatedly against the mounted
    worktree — writing a record per test would litter `logs/boot/`. Keyed on the
    deploy-controlled `TAP_TEST_MODE` settings flag, the same trusted carve as
    the boot invocation self-check.
    """
    from django.conf import settings

    if getattr(settings, "TAP_TEST_MODE", False):
        return NullBootRecord()
    if collections != "defer":
        return BootRecord(profile_id, collections=collections)
    run_id = str(uuid.uuid7())
    mark_first_half(run_id)
    return BootRecord(profile_id, collections=collections, required=True, run_id=run_id)
