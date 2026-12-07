"""Core-owned per-run scratch, and core-swept staging inside a data directory.

`tap_plugins/specs/spec-tap-plugin-data-directory.md`, `req-tap-plugin-datadir-scratch` and
`req-tap-plugin-datadir-staging` (owner rulings PS1-PS4, 2026-12-07, unified-systems-com/tap#1728).

**Run scratch** needs no declaration. A run's context asks for it (``ctx.scratch_dir()``), and core
creates ``<scratch root>/<slug>/<run id>/`` on first use, private to the runtime user. The scratch root
is ``<TAP_PLUGIN_DATA_ROOT>/.tap-runs`` on the plugin data volume, or ``.tap-runs`` under the ephemeral
root when no volume is enabled (scratch is disposable by definition, so it needs no volume; the report
says which). Core removes a run's directory when the run closes, when the mop-up abandons it, and in a
sweep that removes a directory only when its run is no longer running. The name begins with core's
reserved prefix, so it is never mistaken for a plugin directory, an orphan or a stray.

**Staging** is the one place core deletes inside a plugin's own data directory. ``data_dir_stage(slug)``
gives a fresh ``<data dir>/.tap-staging/<id>/`` and holds an exclusive ``flock`` on its sibling
``<id>.lock`` for as long as the stage is in use. The kernel drops that lock when the holder ends,
however it ends, so the sweep removes a stage only when it can take the lock itself: its holder is gone.
A stage name is never reused, so unlinking its lock file cannot let two holders lock two inodes of one
name (the hazard ``_lock`` avoids for the long-lived plugin lock).
"""

from __future__ import annotations

import contextlib
import fcntl
import logging
import os
import re
import stat
import uuid
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

from tap_plugins.datadir import _placement
from tap_plugins.datadir._placement import PluginDataDirectoryError

logger = logging.getLogger(__name__)

#: The scratch root's name under a plugin data root: core's, by the reserved prefix.
RUNS_DIRNAME = ".tap-runs"
#: Staging's name inside a plugin's data directory: core's, by the reserved prefix.
STAGING_DIRNAME = ".tap-staging"
_LOCK_SUFFIX = ".lock"
# The only stage names data_dir_stage makes: uuid4().hex.
_STAGE_NAME = re.compile(r"[0-9a-f]{32}")

#: The child-process environment ``scratch_env`` sets, each to a directory inside the run's scratch
#: (PS3: a library's home-directory cache follows the run, not the container's writable layer).
SCRATCH_ENV_DIRS: dict[str, str] = {
    "HOME": "home",
    "TMPDIR": "tmp",
    "XDG_CACHE_HOME": "xdg/cache",
    "XDG_DATA_HOME": "xdg/data",
    "XDG_STATE_HOME": "xdg/state",
}


class ScratchUnavailable(PluginDataDirectoryError):
    """Run scratch cannot be handed out: outside a run, a bad slug or run id, or an unusable volume."""


def scratch_root() -> tuple[Path, bool]:
    """``(scratch root, ephemeral)``: on the volume when one is enabled and usable, else ephemeral.

    TAP-IMPLEMENTS: req-tap-plugin-datadir-scratch@3d68a2b3093d/7a7850cdc09b (derivation) — where run
        scratch lives is decided here and nowhere else.

    An enabled volume that fails its test refuses (:class:`ScratchUnavailable`): scratch never falls
    back to the ephemeral root because the operator's volume is broken, as a cache never does.
    """
    verdict = _placement.volume_verdict()
    if verdict is None:
        return _placement.EPHEMERAL_ROOT / RUNS_DIRNAME, True
    root = _placement.volume_root()
    if not verdict.usable:
        raise ScratchUnavailable(_placement.volume_refusal(root, verdict))
    assert root is not None  # nosec B101 — a verdict exists only for a configured root
    return root / RUNS_DIRNAME, False


def _private_dir(path: Path) -> None:
    """Create ``path`` 0700, or accept it when it already is a real directory; never follow a link."""
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise ScratchUnavailable(f"{path} is not a real directory; run scratch refuses it") from None


def _run_id(run_id: object) -> str:
    try:
        return str(uuid.UUID(str(run_id)))
    except ValueError:
        raise ScratchUnavailable(f"run scratch needs a run id; {run_id!r} is not one") from None


def run_scratch_dir(slug: str, run_id: object) -> Path:
    """The run's scratch directory, created 0700 on first call; the same path on every later call.

    What ``ctx.scratch_dir()`` returns (`req-tap-plugin-datadir-scratch`); no declaration is read.
    """
    from tap_plugins.datadir._provision import check_slug

    try:
        check_slug(slug)
    except PluginDataDirectoryError as exc:
        raise ScratchUnavailable(str(exc)) from None
    rid = _run_id(run_id)
    root, ephemeral = scratch_root()
    if ephemeral:
        root.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    _private_dir(root)
    _private_dir(root / slug)
    path = root / slug / rid
    _private_dir(path)
    return path.resolve(strict=True)


def scratch_env(path: Path) -> dict[str, str]:
    """The standard child-process environment for a run: HOME, TMPDIR and the XDG homes, all inside it.

    TAP-IMPLEMENTS: req-tap-plugin-datadir-scratch-env@9bbd8e249ff8/7fb4aef1501b (derivation) — the one
        definition of where a run's child processes and libraries keep their home and caches.
    """
    # Never recreates the run's directory itself. Every child is made relative to a descriptor held on the
    # run directory, so if the run ends and its scratch is removed at any moment (after `scratch_dir()`
    # returned, or between two of these mkdirs), creating inside the removed directory fails and this
    # refuses, instead of making a tree no close will remove (tap#1859; #1861 review, Codex 1).
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        run_fd = os.open(path, flags)
    except (FileNotFoundError, NotADirectoryError):
        raise ScratchUnavailable(f"{path} is gone: its run has ended") from None
    env: dict[str, str] = {}
    try:
        for name, relative in SCRATCH_ENV_DIRS.items():
            fd = os.dup(run_fd)
            try:
                for part in Path(relative).parts:
                    try:
                        os.mkdir(part, 0o700, dir_fd=fd)
                    except FileExistsError:
                        pass
                    except FileNotFoundError:
                        raise ScratchUnavailable(f"{path} is gone: its run has ended") from None
                    child = os.open(part, flags, dir_fd=fd)
                    os.close(fd)
                    fd = child
            finally:
                os.close(fd)
            env[name] = str(path / relative)
    finally:
        os.close(run_fd)
    return env


def _roots() -> list[Path]:
    """Every scratch root that may hold run directories now: the volume's (if usable) and the ephemeral one."""
    roots = [_placement.EPHEMERAL_ROOT / RUNS_DIRNAME]
    verdict = _placement.volume_verdict()
    root = _placement.volume_root()
    if verdict is not None and verdict.usable and root is not None:
        roots.insert(0, root / RUNS_DIRNAME)
    return [r for r in roots if r.is_dir() and not r.is_symlink()]


def _remove_tree(path: Path) -> bool:
    """Remove ``path`` and everything in it without following links or crossing a mount; whether it is gone.

    The walk is the purge's (``_purge._remove_contents``): through directory descriptors opened with
    ``O_NOFOLLOW``, and a directory on another device than ``path`` itself (a mount beneath the tree)
    is never entered. Then nothing more is removed, and the tree is left with a log record naming it
    (tap#1859, from the #1857 review).
    """
    from tap_plugins.datadir._purge import _remove_contents

    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return True
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        os.unlink(path)
        return True
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    parent_fd = os.open(path.parent, flags)
    try:
        fd = os.open(path.name, flags, dir_fd=parent_fd)
        try:
            device = os.fstat(fd).st_dev
            if device != os.fstat(parent_fd).st_dev:
                # The tree itself is a mount point: its contents are another filesystem's, never core's to
                # empty (#1861 review, Codex 2).
                raise PluginDataDirectoryError(f"{path} is a mount point on another device; not removed")
            _remove_contents(fd, device, {"bytes": 0, "entries": 0}, path)
        except PluginDataDirectoryError:
            logger.warning("[5c26] core storage: %s holds a mount on another device; left as it is", path)
            return False
        finally:
            os.close(fd)
        os.rmdir(path.name, dir_fd=parent_fd)
    finally:
        os.close(parent_fd)
    return not os.path.lexists(path)


def remove_run_scratch(run_id: object) -> int:
    """Remove the run's scratch directory under every plugin; how many were removed. Never raises.

    Called by core once the run is over: its close, and the mop-up when it abandons it.
    """
    try:
        rid = _run_id(run_id)
    except ScratchUnavailable:
        return 0
    removed = 0
    for root in _roots():
        try:
            slugs = [entry for entry in root.iterdir() if entry.is_dir() and not entry.is_symlink()]
        except OSError:
            continue
        for slug_dir in slugs:
            target = slug_dir / rid
            if not os.path.lexists(target):
                continue
            try:
                if _remove_tree(target):
                    removed += 1
            except OSError as exc:
                logger.warning("[5c19] run scratch: could not remove %s: %s", target, type(exc).__name__)
    return removed


def sweep_scratch(live_run_ids: Callable[[], Iterable[object]]) -> list[str]:
    """Remove every run directory whose run is not running now; the paths removed. Never raises.

    A run's scratch outlives its run only until the next sweep, and a running run's never goes
    (`req-tap-plugin-datadir-scratch`; claimed where core calls it, ``tap_cares.run_lifecycle``).

    ``live_run_ids`` is read once, after the directories are listed: a run that starts in between has
    no directory yet, and one that ends in between is removed by its own close or the next sweep. An
    entry whose name is not a run id is left as it is and logged; core removes only what it created.
    """
    found: list[tuple[str, Path]] = []
    for root in _roots():
        try:
            for slug_dir in sorted(root.iterdir()):
                if not slug_dir.is_dir() or slug_dir.is_symlink():
                    continue
                for entry in sorted(slug_dir.iterdir()):
                    try:
                        found.append((str(uuid.UUID(entry.name)), entry))
                    except ValueError:
                        logger.warning("[5c1a] run scratch: %s is not a run directory; left as it is", entry)
        except OSError as exc:
            logger.warning("[5c1b] run scratch: could not list %s: %s", root, type(exc).__name__)
    if not found:
        return []
    try:
        live = {str(r) for r in live_run_ids()}
    except Exception as exc:  # noqa: BLE001 — without the live set nothing is provably over; remove nothing
        logger.warning("[5c1c] run scratch: could not read the running runs, so nothing was swept: %s", exc)
        return []
    removed: list[str] = []
    for rid, path in found:
        if rid in live:
            continue
        try:
            if _remove_tree(path):
                removed.append(str(path))
        except OSError as exc:
            logger.warning("[5c1d] run scratch: could not remove %s: %s", path, type(exc).__name__)
    if removed:
        logger.info("[5c1e] run scratch: swept %d directory(ies) whose run is over", len(removed))
    return removed


@contextlib.contextmanager
def data_dir_stage(slug: str) -> Iterator[Path]:
    """A fresh staging directory inside plugin *slug*'s data directory, held for the ``with`` block.

    TAP-IMPLEMENTS: req-tap-plugin-datadir-staging@6a8e59b0bf13/6c22a8a04b62 (surface) — where a plugin
        builds a new copy before publishing it with ``os.replace``.

    The plugin moves what it built out of the stage (``os.replace`` onto its live path) inside the
    block. Whatever is left is removed when the block exits, normally or by an exception; a stage whose
    process is killed is removed by the next sweep, once its lock is free.

    A failure to remove the leftover never replaces the block's own outcome. A block that succeeded
    returns normally (the failure is logged by its class only, and the stage and its lock are left for
    the sweep to retry). A block that raised re-raises its own exception (tap#1859).

    **Do not fork without exec while holding a stage.** The lock is a ``flock`` on an open file
    description, and a forked child that does not exec inherits it, so a stage whose creator died stays
    locked, and is kept by the sweep, until that child exits too. That fails safe: nothing live is
    removed, and the space is reclaimed later. ``O_CLOEXEC`` covers a child that execs.
    """
    from tap_plugins.datadir._api import data_dir

    staging = data_dir(slug) / STAGING_DIRNAME
    _private_dir(staging)
    name = uuid.uuid4().hex
    lock = staging / f"{name}{_LOCK_SUFFIX}"
    fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        stage = staging / name
        os.mkdir(stage, 0o700)
        try:
            yield stage
        finally:
            # Never raises: an exception here would replace the block's own (a success, or its error).
            try:
                cleaned = _remove_tree(stage)
            except OSError as exc:
                cleaned = False
                logger.warning("[5c27] staging: could not remove %s after its block: %s", stage, type(exc).__name__)
            if cleaned:
                try:
                    os.unlink(lock)
                except OSError as exc:
                    logger.warning("[5c28] staging: could not remove the lock %s: %s", lock, type(exc).__name__)
            # Otherwise the lock file stays beside what is left, so the sweep retries once it is free.
    finally:
        os.close(fd)


def sweep_staging(slugs: Iterable[str]) -> list[str]:
    """Remove every orphaned stage in these plugins' data directories; the stages removed. Never raises.

    TAP-IMPLEMENTS: req-tap-plugin-datadir-staging@6a8e59b0bf13/33ee02ecfc63 (enforcement) — a stage is
        removed only when its own lock can be taken, that is, when its holder is gone.
    """
    from tap_plugins.datadir._api import data_dir

    removed: list[str] = []
    for slug in slugs:
        try:
            staging = data_dir(slug) / STAGING_DIRNAME
        except PluginDataDirectoryError:
            continue
        if not staging.is_dir() or staging.is_symlink():
            continue
        for lock in sorted(staging.glob(f"*{_LOCK_SUFFIX}")):
            name = lock.name[: -len(_LOCK_SUFFIX)]
            # Only a name data_dir_stage itself makes (uuid4 hex) is ever turned into a path to delete:
            # anything else, an empty or ".." stem included, is left alone (PR #1857 review, Codex 1).
            if not _STAGE_NAME.fullmatch(name):
                logger.warning("[5c24] staging: %s is not a stage lock; left as it is", lock)
                continue
            stage = staging / name
            try:
                fd = os.open(lock, os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW)
            except OSError:
                continue
            try:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue  # its holder is alive
                if not stage.is_dir():
                    # Its creator publishes the lock before it takes it and makes the stage only after:
                    # a lock with no stage may be one caught in that moment, so it is never unlinked
                    # (PR #1857 review, Codex 2 and Grok). A creator killed in that moment leaves a
                    # zero-byte lock file and no stage, which is all that can be left behind.
                    continue
                _remove_tree(stage)
                os.unlink(lock)
                removed.append(str(stage))
            except OSError as exc:
                logger.warning("[5c1f] staging: could not remove %s: %s", stage, type(exc).__name__)
            finally:
                os.close(fd)
    if removed:
        logger.info("[5c20] staging: swept %d orphaned stage(s)", len(removed))
    return removed


def scratch_facts(slug: str, *, budget_s: float) -> dict[str, object]:
    """The report's scratch facts for one plugin: where, how many run directories, measured size."""
    from tap_plugins.datadir import _facts

    try:
        root, ephemeral = scratch_root()
    except ScratchUnavailable as exc:
        return {
            "location": None,
            "path": None,
            "runs": 0,
            "measurement": {"available": False, "reason": str(exc), "measured_at": _facts._now()},
        }
    path = root / slug
    facts: dict[str, object] = {"location": "ephemeral" if ephemeral else "volume", "path": str(path)}
    if not path.is_dir() or path.is_symlink():
        facts.update(
            {
                "runs": 0,
                "measurement": {
                    "available": True,
                    "allocated_bytes": 0,
                    "entry_count": 0,
                    "measured_at": _facts._now(),
                },
            }
        )
        return facts
    try:
        runs = sum(1 for entry in path.iterdir() if entry.is_dir())
    except OSError:
        runs = 0
    measured = _facts.measure(path, budget_s=budget_s)
    measured.pop("executables", None)
    measured.pop("executables_cut", None)
    facts.update({"runs": runs, "measurement": measured})
    return facts


__all__ = [
    "RUNS_DIRNAME",
    "SCRATCH_ENV_DIRS",
    "STAGING_DIRNAME",
    "ScratchUnavailable",
    "data_dir_stage",
    "remove_run_scratch",
    "run_scratch_dir",
    "scratch_env",
    "scratch_facts",
    "scratch_root",
    "sweep_scratch",
    "sweep_staging",
]
