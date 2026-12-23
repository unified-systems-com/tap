"""Serving-profile facts, derived once and read by every process that needs them.

The serving stack is decided in three places that must agree: the gunicorn master
(`docker/gunicorn.conf.py` — how many workers, which worker class, reload or not),
Django settings (`tap/settings.py` — which static mode, and the worker count the
connection budget is derived from), and any future tooling that reports on the
running artifact. Writing the same `os.environ.get(...)` in each of them is exactly
the duplication `derive a fact once` forbids: the day the default worker count moves,
two of the three copies move with it.

So the facts live here, once, and each consumer calls a function.

**Settings-free and stdlib-only on purpose.** The gunicorn config file is imported by
the gunicorn master *before* `tap.wsgi` loads Django, so this module cannot import
`django.conf.settings` — the same constraint `tap.preboot` and `tap.secrets_root`
live under.

**The profile is a named setting, never `DEBUG`.** `DEBUG` governs error presentation
only (`req-tap-serving-debug-scope`); overloading it is how static serving became
debug-dependent in the first place, which is the failure `spec-tap-serving.md` exists
to undo. The dev/prod delta is the short enumerated list in `req-tap-serving-delta`,
and `TAP_SERVE_PROFILE` is the one lever that selects a column of it.

Spec: `specs/spec-tap-serving.md` — `req-tap-serving-server`, `req-tap-serving-static`,
`req-tap-serving-delta`.
"""

from __future__ import annotations

import ipaddress
import math
import os
import re
import sys
from dataclasses import dataclass

# The configured database aliases, for the connection budget below. A stdlib-only,
# Django-free leaf like this module — importing it keeps the gunicorn master's pre-Django
# import of this file working.
from tap.db_aliases import ALL_ALIASES

#: Development: gunicorn with `--reload`, WhiteNoise autorefreshing from the source
#: tree, static served with `max-age=0`. The inner loop several session worktrees
#: edit plugin templates/CSS/JS in, continuously.
PROFILE_DEVELOPMENT = "development"

#: Production: the same gunicorn, the same WhiteNoise finders mode, no reloader.
PROFILE_PRODUCTION = "production"

#: Valid values of `TAP_SERVE_PROFILE`.
PROFILES = (PROFILE_DEVELOPMENT, PROFILE_PRODUCTION)

#: The profile an unset environment gets. Production is the fail-safe default: an
#: operator who never heard of this variable gets no source-watching reloader and
#: no zero-length cache headers. Development is opted into by the dev compose file.
DEFAULT_PROFILE = PROFILE_PRODUCTION

#: Sync workers, when `TAP_WEB_WORKERS` says nothing.
#:
#: Explicit, and explicitly not `multiprocessing.cpu_count()`-derived: the worker
#: count is an INPUT to the connection budget (`req-tap-serving-connection-budget`),
#: and a budget computed from a number that changes with the host is not a budget.
#: Three sync workers is enough concurrency for the HTMX panel pages (each panel is
#: its own request) while keeping the ceiling — workers x aliases — small enough to
#: sit far under PostgreSQL's default `max_connections` of 100 alongside the
#: steady_queue process tree.
DEFAULT_WORKERS = 3

#: The one worker class this spec permits. A sync worker is a forked process handling
#: one request at a time, so it holds exactly one connection per configured alias and
#: the ceiling is arithmetic rather than an estimate. Async/gevent classes forfeit
#: that property — which is the 2026-09-15 incident (`req-tap-serving-server-2`).
WORKER_CLASS = "sync"


def serve_profile() -> str:
    """Return the configured serving profile, defaulting to production.

    An unrecognised value is not silently coerced: a typo'd `TAP_SERVE_PROFILE`
    would otherwise fall back to production on a developer's machine and take the
    reloader away with no message.

    Raises:
        ValueError: if `TAP_SERVE_PROFILE` is set to something outside `PROFILES`.
    """
    raw = os.environ.get("TAP_SERVE_PROFILE", "").strip().lower()
    if not raw:
        return DEFAULT_PROFILE
    if raw not in PROFILES:
        raise ValueError(f"TAP_SERVE_PROFILE={raw!r} is not one of {PROFILES} (spec-tap-serving.md)")
    return raw


def is_development() -> bool:
    """True when the development column of the dev/prod delta applies."""
    return serve_profile() == PROFILE_DEVELOPMENT


def worker_count() -> int:
    """Return the gunicorn sync-worker count.

    Named configuration, readable at runtime, never a library default
    (`req-tap-serving-server-3`) — because the connection budget is derived from it.

    Raises:
        ValueError: if `TAP_WEB_WORKERS` is not a positive integer.
    """
    raw = os.environ.get("TAP_WEB_WORKERS", "").strip()
    if not raw:
        return DEFAULT_WORKERS
    try:
        count = int(raw)
    except ValueError as exc:
        raise ValueError(f"TAP_WEB_WORKERS={raw!r} is not an integer") from exc
    if count < 1:
        raise ValueError(f"TAP_WEB_WORKERS={raw!r} must be at least 1")
    return count


def refuse_generic_gunicorn_env_override() -> None:
    """Refuse `GUNICORN_CMD_ARGS`, which outranks every value in the config file.

    Read from `gunicorn/app/base.py` 23.0.0 `load_config()`: the config FILE is loaded
    first, then `GUNICORN_CMD_ARGS` is parsed and applied over it, then the command line.
    So an environment variable can restate any setting `docker/gunicorn.conf.py` decides —
    `--forwarded-allow-ips=*` to widen proxy trust, `--timeout` to break the budget
    derivation, `--worker-class` to forfeit the connection budget — from outside this
    repository, after every check here has passed.

    That makes it the general case of the specific lever `forwarded_allow_ips` was pinned
    to close, and closing one while the other stands is the shape this codebase keeps
    finding: a control that exists, reads as effective, and is outranked. The file is the
    configuration, so the variable is refused rather than merged.

    An empty or whitespace value is not a refusal: `shlex.split("")` is `[]`, which
    overrides nothing, and refusing it would fail on an innocuous `ENV GUNICORN_CMD_ARGS=`.

    What this does NOT cover: gunicorn applies COMMAND-LINE arguments after both the config
    file and this variable, so a launcher that appended flags would outrank the file just as
    the variable would. Nothing can be refused from in here — the config file cannot see the
    argv that will be applied to it. `docker/entrypoint.sh` execs a fixed command line with
    no passthrough and compose declares no `command:` for the web service, so there is
    nothing to append through today; keeping it that way is the entrypoint's contract.

    Called at config-file import, which runs BEFORE gunicorn applies the variable — the
    only moment at which refusing still means anything.

    Raises:
        RuntimeError: if `GUNICORN_CMD_ARGS` carries any argument.
    """
    raw = os.environ.get("GUNICORN_CMD_ARGS", "").strip()
    if raw:
        # The value is NOT echoed. `--raw-env API_TOKEN=...` is a legitimate gunicorn
        # option, so the rejected value can carry a credential, and this message goes to
        # stderr — i.e. into container and CI logs. A refusal path must not be the thing
        # that leaks what it refused.
        raise RuntimeError(
            "GUNICORN_CMD_ARGS is set (value not echoed: it can carry credentials via --raw-env) and "
            "gunicorn applies it AFTER this config file, so it "
            "silently outranks every value the file decides — including the proxy trust, worker class "
            "and timeout budgets it exists to state. Refused. Change docker/gunicorn.conf.py, or use a "
            "named TAP_* lever (TAP_WEB_WORKERS, TAP_WEB_TIMEOUT, TAP_SEARCH_STATEMENT_TIMEOUT, "
            "TAP_WORKER_TMP_DIR). See specs/spec-tap-serving.md req-tap-serving-server-5."
        )


#: Directory the gunicorn worker heartbeat file is created in (`worker_tmp_dir`).
#:
#: Authored here ONCE and read by `docker/gunicorn.conf.py`; the compose `tmpfs:` entry
#: that makes this path RAM-backed names the same literal, and a test compares the two
#: rather than trusting them to stay equal (`tap/tests/test_serving_stack.py`). YAML
#: cannot import Python, so the mount target cannot literally call this constant — but a
#: verified copy is not a second derivation.
#:
#: Why not the default (`None`, i.e. the container's `/tmp`): every heartbeat is a
#: filesystem metadata write (`os.utime` on the open fd — `gunicorn/workers/workertmp.py`
#: 23.0.0), and `/tmp` here is the overlay root, verified from `/proc/mounts` inside a
#: running web container 2026-09-17: there is no separate tmpfs for `/tmp`. RAM is the
#: right home for a zero-byte file the arbiter reads on every liveness check.
#:
#: Why not `/dev/shm`, the folklore answer: that is POSIX shared memory's namespace with
#: a 64MB default budget shared with anything else in the container that wants shared
#: memory. The heartbeat file needs none of that budget — `workertmp.py` creates it with
#: `tempfile.mkstemp` and unlinks it immediately, so it holds one inode and zero bytes —
#: it needs a RAM-backed directory that is ours (tap#504, ruled 2026-09-17).
WORKER_TMP_DIR = "/run/tap-gunicorn"


#: Filesystem types that mean "this directory is RAM, not a disk".
#:
#: `tmpfs` is what a compose `tmpfs:` mount and a Kubernetes `emptyDir{medium: Memory}`
#: both produce; `ramfs` is its unbounded elder, which some minimal runtimes still use.
#: Anything else — `overlay`, `ext4`, `xfs`, a virtiofs share — is a disk.
RAM_BACKED_FILESYSTEMS = frozenset({"tmpfs", "ramfs"})


def filesystem_type(path: str) -> str | None:
    """Return the filesystem type `path` lives on, or None when that is not observable.

    Three states, never two. Python exposes no `statfs`, so this reads Linux's
    `/proc/self/mountinfo` and takes the LONGEST mount point containing `path` — the one
    that actually governs it. Off Linux, or with `/proc` unavailable, the answer is
    genuinely unknown and the caller must not read that as "disk" OR as "RAM".

    Args:
        path: An existing absolute path.

    Returns:
        The filesystem type (e.g. `tmpfs`, `overlay`, `ext4`), or None if `/proc/self/mountinfo`
        cannot be read or names no mount containing `path`.
    """
    try:
        with open("/proc/self/mountinfo", encoding="utf-8") as handle:
            lines = handle.readlines()
    except OSError:
        return None

    real = os.path.realpath(path)
    best_point = ""
    best_type: str | None = None
    for line in lines:
        # `<id> <parent> <maj:min> <root> <mount point> <options> [tags...] - <fstype> <source> ...`
        pre, sep, post = line.partition(" - ")
        if not sep:
            continue
        fields = pre.split()
        post_fields = post.split()
        if len(fields) < 5 or not post_fields:
            continue
        point = fields[4].replace("\\040", " ")
        if (real == point or real.startswith(point.rstrip("/") + "/")) and len(point) >= len(best_point):
            best_point, best_type = point, post_fields[0]
    return best_type


def worker_tmp_dir() -> str:
    """Return the heartbeat directory, refusing a missing one and an observably disk-backed one.

    Refuses early, and refuses on what it can see — the summary line says "observably"
    because the third state below is real and this function is not fail-closed across all
    three. gunicorn already refuses a missing
    `worker_tmp_dir` (`workertmp.py` raises `RuntimeError("%s doesn't exist. Can't create
    workertmp.")`), but it does so when the FIRST WORKER FORKS, several seconds and one
    Django import into boot. Calling this from the config file moves the same refusal to
    config-load time and attaches a message naming what to mount.

    **Existence is not the property we want.** A directory that exists satisfies a presence
    check while sitting on the disk-backed overlay this setting exists to leave — and
    `TAP_WORKER_TMP_DIR` makes that one environment variable away. So the filesystem type
    is checked against its source rather than assumed from the path's presence, and the
    three states are kept distinct:

    - RAM-backed (`tmpfs` / `ramfs`) — proceed.
    - Observably something else — refuse. A configuration that reads as fixed and is not
      is worse than one that is plainly broken.
    - Not observable (no readable `/proc/self/mountinfo`) — proceed, and say so on stderr.
      Absence of evidence is not evidence of a disk, and the outcome in that state is the
      pre-existing status quo rather than a new harm. It is also the door a hardened
      runtime that masks `/proc` could walk a disk-backed directory through, so whether
      this state should refuse instead is an open decision, not a settled one: tap#533.

    Returns:
        The absolute path gunicorn should create heartbeat files in.

    Raises:
        RuntimeError: if the configured directory does not exist, or observably is not
            RAM-backed.
    """
    path = os.environ.get("TAP_WORKER_TMP_DIR", "").strip() or WORKER_TMP_DIR
    if not os.path.isdir(path):
        raise RuntimeError(
            f"gunicorn worker_tmp_dir {path!r} does not exist. It is declared as a tmpfs mount in "
            "docker-compose.yml; a runtime that does not use that compose file must mount a small "
            "RAM-backed directory at this path (or point TAP_WORKER_TMP_DIR at one). "
            "See specs/spec-tap-serving.md req-tap-serving-server-5."
        )

    fs_type = filesystem_type(path)
    if fs_type is None:
        print(
            f"NOTE: cannot observe the filesystem behind gunicorn worker_tmp_dir {path!r} "
            "(no /proc/self/mountinfo) — proceeding without confirming it is RAM-backed.",
            file=sys.stderr,
        )
    elif fs_type not in RAM_BACKED_FILESYSTEMS:
        raise RuntimeError(
            f"gunicorn worker_tmp_dir {path!r} is on a {fs_type!r} filesystem, not RAM "
            f"({'/'.join(sorted(RAM_BACKED_FILESYSTEMS))}). Every worker heartbeat is a filesystem "
            "metadata write and the arbiter kills a worker whose heartbeat goes stale, so this path "
            "must be a RAM-backed mount — docker-compose.yml declares one; other runtimes must mount "
            "their own. See specs/spec-tap-serving.md req-tap-serving-server-5."
        )
    return path


# ---------------------------------------------------------------------------
# The four time budgets (`req-tap-serving-budgets`)
#
# A request's life is governed by four timers owned by four different layers, and
# they only mean anything as a set. Stated once here, in the order they bite:
#
#   1. STATEMENT bound    — PostgreSQL `statement_timeout`, PER STATEMENT.
#   2. WORKER TIMEOUT     — gunicorn's `timeout`; the arbiter's heartbeat watchdog,
#                           and for a SYNC worker the de-facto whole-request deadline.
#   3. GRACEFUL DRAIN     — gunicorn's `graceful_timeout`; how long in-flight work
#                           gets after the MASTER is told to stop.
#   4. CONTAINER STOP     — compose `stop_grace_period`; how long Docker waits before
#                           SIGKILL. It is the outermost, so it must be the largest of
#                           the shutdown pair (3 and 4).
#
# Derived, not re-typed: (2) is computed from (1) here, so an operator who moves the
# statement bound moves the watchdog with it and the two can never disagree silently.
# (3) and (4) are authored here and the compose file's value is verified against the
# constant by a test.
# ---------------------------------------------------------------------------

#: PostgreSQL's duration units. A bare integer means milliseconds; `0` means DISABLED.
#: https://www.postgresql.org/docs/current/config-setting.html
_PG_DURATION_UNITS = {"us": 1e-6, "ms": 1e-3, "s": 1.0, "min": 60.0, "h": 3600.0, "d": 86400.0}


def postgres_duration_seconds(raw: str) -> float | None:
    """Parse a PostgreSQL duration setting into seconds.

    Three states, never two: a duration, DISABLED (PostgreSQL's `0`, meaning no bound at
    all), or a refusal. A value we cannot parse is not quietly treated as the default —
    the whole point of parsing it is that another timer is derived from it.

    Args:
        raw: A PostgreSQL duration string, e.g. `30s`, `500ms`, `2min`, or a bare integer
            (milliseconds, per PostgreSQL's own rule).

    Returns:
        The duration in seconds, or None when the setting is disabled (`0`).

    Raises:
        ValueError: if the value is not a duration PostgreSQL would accept.
    """
    text = raw.strip().lower()
    if not text:
        raise ValueError("empty PostgreSQL duration")
    for unit in sorted(_PG_DURATION_UNITS, key=len, reverse=True):
        if text.endswith(unit):
            number, factor = text[: -len(unit)].strip(), _PG_DURATION_UNITS[unit]
            break
    else:
        number, factor = text, _PG_DURATION_UNITS["ms"]  # bare integer == milliseconds
    try:
        amount = float(number)
    except ValueError as exc:
        raise ValueError(f"{raw!r} is not a PostgreSQL duration (e.g. '30s', '500ms', '2min')") from exc
    if not math.isfinite(amount):
        # `float()` happily parses "nan" and "inf". NaN is the dangerous one: every
        # comparison against it is False, so a NaN bound would sail through the
        # `timeout <= bound` check in `worker_timeout()` and silently disable the very
        # invariant that check exists to hold.
        raise ValueError(f"{raw!r} is not a finite duration")
    if amount < 0:
        raise ValueError(f"{raw!r} is a negative duration")
    return None if amount == 0 else amount * factor


#: Budget 1, the STATEMENT bound: PostgreSQL aborts any single statement that runs longer.
#:
#: Authored here rather than in `tap/settings.py` because it is now an INPUT to the worker
#: timeout, which the gunicorn master must compute before Django exists. Django settings
#: read this same function, so there is one value, not two
#: (`req-grid-traversal-exec-resource-bounds.sec` still owns *why* the bound exists).
SEARCH_STATEMENT_TIMEOUT_DEFAULT = "30s"


def search_statement_timeout() -> str:
    """Return the configured PostgreSQL `statement_timeout` for the search connection."""
    return os.environ.get("TAP_SEARCH_STATEMENT_TIMEOUT", "").strip() or SEARCH_STATEMENT_TIMEOUT_DEFAULT


#: Everything in a request that is NOT the single slowest statement: connection
#: acquisition, the OTHER statements a view issues, serialization, template rendering.
#:
#: Authored as a headroom rather than as a total, so the relationship to the statement
#: bound survives the operator moving it.
REQUEST_OVERHEAD_HEADROOM_SECONDS = 30


def worker_timeout() -> int:
    """Return budget 2: gunicorn's `timeout`, derived from the statement bound.

    **What this timer actually is.** The arbiter compares `now - worker.tmp.last_update()`
    against `cfg.timeout` and sends SIGABRT when it is exceeded (`gunicorn/arbiter.py`
    23.0.0, `murder_workers`). It is a HEARTBEAT watchdog, not a request deadline — but a
    sync worker only heartbeats between requests (`workers/sync.py` notifies at the top of
    its accept loop), so for this worker class the watchdog IS the whole-request deadline.
    That coupling is why this number is derived from a database bound at all.

    **What it is not.** It is not a guarantee that a request fits. A single response can
    issue several statements — the Gryphon path query, then the Entity fetch, then the Edge
    fetch — and `statement_timeout` applies to EACH. The bounds do not compose into a
    whole-request budget, so `statement_timeout * N` can exceed this timer and such a
    request is killed by the watchdog. That is a deliberate choice: N is not knowable
    across views, and a watchdog sized for the worst imaginable N would no longer detect a
    wedged worker. The missing whole-request budget is tracked as tap#530.

    Returns:
        Seconds of silence after which the arbiter kills a worker.

    Raises:
        ValueError: if `TAP_WEB_TIMEOUT` is not a positive integer, if it does not exceed
            the statement bound (the two would then disagree), or if the statement bound is
            disabled and no explicit timeout was given (nothing left to derive from).
    """
    bound = postgres_duration_seconds(search_statement_timeout())

    explicit = os.environ.get("TAP_WEB_TIMEOUT", "").strip()
    if explicit:
        try:
            value = int(explicit)
        except ValueError as exc:
            raise ValueError(f"TAP_WEB_TIMEOUT={explicit!r} is not an integer") from exc
        if value < 1:
            raise ValueError(f"TAP_WEB_TIMEOUT={explicit!r} must be at least 1")
        if bound is not None and value <= bound:
            raise ValueError(
                f"TAP_WEB_TIMEOUT={value}s does not exceed statement_timeout={bound:g}s, so the arbiter "
                "would kill a worker while PostgreSQL still permits the statement it is waiting on. "
                "Raise the timeout or lower TAP_SEARCH_STATEMENT_TIMEOUT."
            )
        return value

    if bound is None:
        raise ValueError(
            "TAP_SEARCH_STATEMENT_TIMEOUT is disabled ('0'), so there is no database bound to derive "
            "the gunicorn worker timeout from. Set TAP_WEB_TIMEOUT explicitly, and know that a request "
            "may then outlive it. See specs/spec-tap-serving.md req-tap-serving-budgets."
        )
    return math.ceil(bound) + REQUEST_OVERHEAD_HEADROOM_SECONDS


#: Budget 3, the GRACEFUL DRAIN: how long in-flight work gets once the MASTER is stopping.
#:
#: Used by exactly one code path — `Arbiter.stop()` — which SIGTERMs the workers, waits up
#: to this long, then SIGKILLs whatever is left (`gunicorn/arbiter.py` 23.0.0 line ~390).
#: It governs the master's own shutdown and NOTHING else: a source reload does not enter
#: `stop()`, and this timer cannot produce the SIGABRT seen there (see `worker_timeout`).
#:
#: It is deliberately SHORTER than the watchdog, which is a decision, not an oversight: a
#: request is permitted to run for `worker_timeout()` seconds, so a shutdown CAN cut one
#: short. TAP accepts that. A restart must not wait out a pathological request; the v0
#: request path is overwhelmingly read-only, writes go through the service layer in short
#: transactions, and a connection lost mid-transaction is rolled back by PostgreSQL rather
#: than left half-applied. The cost is a dropped response, not a corrupt grid.
GRACEFUL_DRAIN_SECONDS = 20

#: Budget 4, the CONTAINER STOP allowance: what compose gives the container before SIGKILL.
#:
#: Must exceed the drain, or Docker kills the container mid-drain and budget 3 is fiction —
#: which is what Docker's 10s default was doing to a 30s drain.
#:
#: The signal DOES reach gunicorn: measured under tap#502 (merged), a SIGTERM to the
#: container produced `Handling signal: term`, three clean `Worker exiting` lines, master
#: shutdown and container exit 0 in **2.3s** through the old `uv run` wrapper and **1.37s**
#: with the arbiter exec'd as PID 1. Delivery is observed, not assumed — what was broken in
#: tap#502 was orphan REAPING, never shutdown.
#:
#: So the margin above the drain is not a wait for anything measured to take time. It is
#: headroom for the master's post-drain work — SIGKILLing whatever the drain did not
#: retire, closing listeners, exiting — to finish inside the allowance rather than be cut
#: by Docker's own SIGKILL. Note what it is NOT for: the entrypoint's `trap ... EXIT` that
#: kills the steady_queue supervisor cannot fire, because `exec` replaced that shell
#: (tap#229). Those processes end with the container, not with a teardown this budget
#: waits on.
#:
#: 30s is therefore a ceiling, not a cost: observed shutdowns finish in under two seconds,
#: and the budget only binds when a request is still draining.
CONTAINER_STOP_GRACE_SECONDS = 30


# ---------------------------------------------------------------------------
# The connection budget (req-tap-serving-connection-budget)
# ---------------------------------------------------------------------------
# PostgreSQL's `max_connections` is DERIVED from the process model rather than authored
# beside it. Left at PostgreSQL's default of 100 it is not a budget; it is the absence of
# one wearing a budget's clothes — and on 2026-09-15 the demo-dev stack reached 100/100
# and stopped serving (tap#460, tap#471).
#
# The unit is a CONNECTION-HOLDING THREAD, not a process. "One connection per worker" is
# true of gunicorn sync workers and false of everything else in the artifact: the
# steady_queue supervisor forks one process per worker config, each running `threads`
# independent holders, with a dispatcher polling on its own.
#
# Every term below is a named constant multiplied by the others, so changing the worker
# count or a queue's thread count changes the computed ceiling
# (req-tap-serving-connection-budget-3) instead of leaving two numbers free to disagree.

#: steady_queue's per-queue thread counts. AUTHORED HERE and read by `tap/settings.py`
#: when it builds `STEADY_QUEUE`, so the queue configuration and the budget derived from
#: it are one fact. (This module is settings-free, so the budget cannot read the Django
#: setting; the dependency therefore runs the other way.)
QUEUE_THREADS: dict[str, int] = {"preflight": 1, "scheduler": 1, "default": 3}

#: The workflow queue (req-tap-cares-workflow-queue-1, Q128a). Its pool size is NOT in QUEUE_THREADS: it is a required boot
#: setting with no code default, read from TAP_WORKFLOW_POOL by `workflow_pool()`, and set to 4 in every shipped
#: deployment (docker-compose.yml, and any record that carries the queue setting; George Q128a, 2026-12-14).
WORKFLOW_QUEUE = "workflow"
WORKFLOW_POOL_ENV = "TAP_WORKFLOW_POOL"


#: The one syntax the pool accepts, in Python and in the entrypoint alike: strict digits, no sign, no padding,
#: no leading zero, at least 1. " 4 " and "00" are refused in both places.
WORKFLOW_POOL_PATTERN = r"[1-9][0-9]*"


def workflow_pool(raw: str | None = None) -> int:
    """The workflow queue's pool size: required, strict digits with no padding, at least 1, no default (Q128a, Q85c).

    `raw` is the value to read; by default it is the environment's. A missing or malformed value raises, so a
    deployment that does not declare the pool does not start, rather than running with a guessed size.
    """
    import os
    import re

    value = os.environ.get(WORKFLOW_POOL_ENV, "") if raw is None else raw
    if not value:
        raise ValueError(f"{WORKFLOW_POOL_ENV} is required (the workflow queue's pool size, Q128a) and has no default")
    if re.fullmatch(WORKFLOW_POOL_PATTERN, value) is None:
        raise ValueError(
            f"{WORKFLOW_POOL_ENV} must be digits with no sign, padding or leading zero, at least 1; got {value!r}"
        )
    return int(value)


def queue_processes(pool: int) -> int:
    """The processes of the queue model at this pool: the supervisors, plus one per worker config (every queue)."""
    return QUEUE_SUPERVISORS + len(queue_threads(pool))


def queue_threads(pool: int) -> dict[str, int]:
    """Every queue a worker serves: the thread table, plus the workflow queue at its declared pool."""
    return {**QUEUE_THREADS, WORKFLOW_QUEUE: pool}


#: The queue collector `self_test_only` runs go to (req-tap-aws-runtime-8). Its worker is the
#: only one running in stage 2, so a self-test can complete while no real job can run.
PREFLIGHT_QUEUE = "preflight"

#: Which supervisor a `manage.py steady_queue` process is: `preflight` (stage 2: the preflight
#: worker only, no dispatcher, no recurring scheduler) or `full` (stage 3: the scheduler and
#: default workers, the dispatcher and the recurring scheduler). Read by settings.STEADY_QUEUE.
QUEUE_SUPERVISOR_ENV = "TAP_QUEUE_SUPERVISOR"
QUEUE_SUPERVISOR_PREFLIGHT = "preflight"
QUEUE_SUPERVISOR_FULL = "full"

#: Who fires stage 3: `entrypoint` (development hosts and Codespaces: the container fires it
#: itself) or `host` (the single box: the host fires it after the start's health gate).
#: Required; the entrypoint refuses to start without it.
QUEUE_STAGE3_TRIGGER_ENV = "TAP_QUEUE_STAGE3_TRIGGER"
QUEUE_STAGE3_TRIGGERS = ("entrypoint", "host")

#: The file whose appearance starts stage 3, on a tmpfs the container owns.
QUEUE_STAGE3_FLAG = "/run/tap-queue/stage3"

#: This launch's id, written by the entrypoint on the same tmpfs at every container start. A boot
#: record carries it, so `boot --collections only` can tell a first half run in this launch from
#: one left by an earlier launch (req-tap-aws-runtime-8, Issue# 1593 - tap).
QUEUE_LAUNCH_FILE = "/run/tap-queue/launch"

#: The run id of this launch's latest `boot --collections defer`, written on the same tmpfs BEFORE
#: that boot's record. `boot --collections only` reads exactly that run's record, so a first half
#: whose record never got written, or cannot be read, stops the second half (Q78a, Issue# 1593 - tap).
QUEUE_FIRST_HALF_FILE = "/run/tap-queue/first-half"

#: The lock a `boot --collections defer` or `only` holds for its whole run, on the same tmpfs, so
#: the two halves of a split boot never overlap (Issue# 1596 - tap).
QUEUE_SPLIT_BOOT_LOCK_FILE = "/run/tap-queue/split-boot.lock"

#: The steady_queue dispatcher polls the ready set on its own connection.
QUEUE_DISPATCHERS = 1

#: One supervisor process plus one process per worker config, each holding a connection of
#: its own for the heartbeat/claim bookkeeping that is itself a database write — which is
#: what made the 2026-09-15 exhaustion take out the collector pipeline as well as the web
#: UI: the heartbeat could not write, the worker went stale, and the job it had claimed sat
#: RUNNING for 19 hours.
QUEUE_SUPERVISORS = 2  # stage 2's preflight supervisor and stage 3's full one
# The process count of the queue model is `queue_processes(pool)` below: one per worker config, the workflow queue's
# included. It is not a constant, because the workflow queue's pool is declared at boot (Q128a).


#: A rolling restart runs old and new workers at once, so peak demand is briefly twice the
#: steady state. The budget is sized for the peak; a ceiling that only covers steady state
#: is a ceiling that fails exactly when a deploy is in flight.
RESTART_OVERLAP_FACTOR = 2

#: `manage.py` invocations (boot, imports, ad-hoc shells), `psql`, and the health probe.
#: Not derived from anything — an allowance, named as one.
ADMIN_SESSION_HEADROOM = 10

#: The parallel test lane's holders, for the DEVELOPMENT / CI cluster only (`scripts/test`
#: runs pytest-xdist with `-n auto`). Each xdist worker is its own process holding one
#: connection per alias, plus a maintenance connection while it clones the template DB.
#: 32 is an upper bound on what `auto` resolves to on the machines this runs on, not a
#: measurement of one run.
TEST_LANE_WORKERS = 32
TEST_LANE_MAINTENANCE_CONNECTIONS_PER_WORKER = 1


#: The most import worker processes all live runs may hold together, on this instance
#: (req-tap-cares-collector-parallel rule 20; maintainer ruling, make-it-fast Q175a, 2026-12-05).
#: One required setting with NO default: an instance that does not set it admits no run that
#: declares more than one import worker. Each worker is a process of about 300 MB holding one
#: database connection, so the number is the operator's statement of what the box can carry, and
#: the connection budget below grows by it.
IMPORT_WORKERS_TOTAL_ENV = "TAP_IMPORT_WORKERS_TOTAL"


def import_workers_total() -> int | None:
    """The instance's total of in-run import workers, or None when it sets none.

    None is not a number to compute with: it means the instance made no statement, and admission
    refuses a run that asks for more than one worker. 0 is a statement: no parallel import on
    this instance (maintainer ruling, make-it-fast Q181c).

    Raises:
        ValueError: if `TAP_IMPORT_WORKERS_TOTAL` is set and is not a non-negative integer.
    """
    raw = os.environ.get(IMPORT_WORKERS_TOTAL_ENV, "").strip()
    if not raw:
        return None
    try:
        total = int(raw)
    except ValueError as exc:
        raise ValueError(f"{IMPORT_WORKERS_TOTAL_ENV}={raw!r} is not an integer") from exc
    if total < 0:
        raise ValueError(f"{IMPORT_WORKERS_TOTAL_ENV}={raw!r} must not be negative")
    return total


def connection_budget(
    *,
    web_workers: int | None = None,
    aliases: int | None = None,
    test_lane_workers: int = 0,
    import_workers: int | None = None,
) -> int:
    """The `max_connections` ceiling this process model needs.

    `web_workers` defaults to the RUNNING gunicorn worker count — the same function the
    gunicorn master reads — so the budget is arithmetic on the configuration in force
    rather than on a guess about it. `test_lane_workers` adds the parallel-test allowance
    and is zero for a serving deployment: the test lane is a property of the development
    cluster, not of the product. `import_workers` defaults to the instance's
    `TAP_IMPORT_WORKERS_TOTAL` (nothing when it sets none): each in-run import worker holds one
    connection, and admission keeps the live total at or under that number across every run, so
    the term is not doubled for a restart.

    HONEST LIMIT: this is the demand the process model implies. Whether a running artifact
    stays under it is `req-tap-serving-connection-budget-2`, which needs a loaded instance
    to observe and is NOT observed by anything that calls this function.
    """
    running_workers = worker_count() if web_workers is None else web_workers
    threads = queue_threads(workflow_pool())
    holders = running_workers + queue_processes(workflow_pool()) + QUEUE_DISPATCHERS + sum(threads.values())
    alias_count = len(ALL_ALIASES) if aliases is None else aliases
    serving_demand = holders * alias_count * RESTART_OVERLAP_FACTOR
    test_demand = test_lane_workers * (alias_count + TEST_LANE_MAINTENANCE_CONNECTIONS_PER_WORKER)
    import_demand = (import_workers_total() or 0) if import_workers is None else import_workers
    return serving_demand + test_demand + import_demand + ADMIN_SESSION_HEADROOM


def database_max_connections() -> int | None:
    """The connection ceiling the running database states (`SHOW max_connections`), or None.

    None where the database is not PostgreSQL: there is no ceiling of this kind to read, and
    nothing is assumed for it. Read from the database itself, on the default alias, because the
    ceiling is the database's fact and no file this process can see states it.
    """
    from django.db import connection

    if connection.vendor != "postgresql":
        return None
    with connection.cursor() as cursor:
        cursor.execute("SHOW max_connections")
        return int(cursor.fetchone()[0])


def import_workers_database_shortfall() -> str:
    """Why this instance's database cannot carry its `TAP_IMPORT_WORKERS_TOTAL`, or "" when it can.

    The budget grows by the total (above), and a budget is only arithmetic: an operator who sets
    the total and leaves the database's ceiling where it was has a budget the database does not
    honour, and would learn it when connections ran out. So the ceiling is read from the database
    when a run that declares workers is admitted and again when it starts, and a database below the budget is said
    so, by name, before any worker exists (maintainer ruling, make-it-fast Q185a, 2026-12-05).

    The budget compared is the serving one, with no test lane: the workers are the product's.
    An instance that sets no total, or 0, asks the database for nothing here.
    """
    total = import_workers_total()
    if not total:
        return ""
    ceiling = database_max_connections()
    if ceiling is None:
        return ""
    budget = connection_budget()
    if ceiling >= budget:
        return ""
    return (
        f"this instance's {IMPORT_WORKERS_TOTAL_ENV} = {total} takes its connection budget to {budget}, and its "
        f"database allows max_connections = {ceiling}. Raise the database's max_connections to at least "
        f"{budget}, or lower {IMPORT_WORKERS_TOTAL_ENV}"
    )


def development_connection_budget() -> int:
    """The ceiling the DEVELOPMENT / CI cluster declares, including the test lane.

    Declared as a literal in `docker-compose.yml` and `docker-compose.ci.yml` because YAML
    cannot import Python; `tap/tests/test_connection_budget.py` compares those literals
    against this function and fails when they drift — the same declare-and-verify shape
    the gunicorn heartbeat mount and the container stop allowance already use.
    """
    # No import workers: the literal is the cluster's own, and does not move when a developer
    # sets `TAP_IMPORT_WORKERS_TOTAL` for a session. The test lane's allowance is what a
    # session's workers fit inside, and `import_workers_database_shortfall` says when they do not.
    return connection_budget(test_lane_workers=TEST_LANE_WORKERS, import_workers=0)


# ---------------------------------------------------------------------------
# The trusted proxy: one declaration, read by gunicorn and by Django (tap#503).
# ---------------------------------------------------------------------------

#: The scheme header a trusted proxy sets, in Django's META form with its secure value:
#: "HTTP_X_FORWARDED_PROTO,https". Unset: no proxy is trusted.
TRUSTED_PROXY_HEADER_ENV = "TAP_SECURE_PROXY_SSL_HEADER"
#: The peers allowed to set it: comma-separated addresses or networks ("172.18.0.0/16").
#: Required with the header, refused without it. `*` and the any-address networks are
#: refused: they would let any client claim HTTPS.
TRUSTED_PROXY_IPS_ENV = "TAP_TRUSTED_PROXY_IPS"

#: A request header in Django's META form. Anything else (`REMOTE_ADDR`, `wsgi.url_scheme`)
#: would let the middleware drop non-header request data, or name a header no proxy sends.
_META_HEADER = re.compile(r"\AHTTP_[A-Z0-9_]+\Z")
#: `X-Forwarded-For` in Django's META form: the client address (req-tap-serving-proxy-5), so it can
#: never be the scheme header, which the middleware keeps while it rewrites or drops this one.
FORWARDED_FOR_META_HEADER = "HTTP_X_FORWARDED_FOR"


class TrustedProxyError(ValueError):
    """The trusted-proxy declaration is malformed or half-declared."""


@dataclass(frozen=True)
class TrustedProxy:
    """Who may tell TAP a request arrived over HTTPS, and how (req-tap-serving-proxy-1)."""

    #: Django META form, e.g. "HTTP_X_FORWARDED_PROTO".
    header: str
    #: The value that means "secure", e.g. "https".
    value: str
    #: The peers whose header is believed.
    peers: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]

    @property
    def wire_header(self) -> str:
        """The header as sent on the wire and as gunicorn names it: "X-FORWARDED-PROTO"."""
        return self.header.removeprefix("HTTP_").replace("_", "-").upper()

    def trusts(self, peer: str) -> bool:
        """Whether ``peer`` (an address string) is one of the declared proxies."""
        try:
            address = ipaddress.ip_address(peer)
        except ValueError:
            return False
        return any(address in network for network in self.peers)


def trusted_proxy() -> TrustedProxy | None:
    """The trusted-proxy declaration, or None when no proxy is trusted.

    TAP-IMPLEMENTS: req-tap-serving-proxy@ce4ec05639f4/26e55bb8b687 (derivation) — the one place the trusted proxy is
        decided; gunicorn's `secure_scheme_headers`/`forwarded_allow_ips` and Django's
        `SECURE_PROXY_SSL_HEADER` plus its peer check all read this.

    Both halves are declared together or not at all; anything malformed fails closed.
    """
    raw_header = os.environ.get(TRUSTED_PROXY_HEADER_ENV, "").strip()
    raw_ips = os.environ.get(TRUSTED_PROXY_IPS_ENV, "").strip()
    if not raw_header and not raw_ips:
        return None
    if not raw_header:
        raise TrustedProxyError(f"{TRUSTED_PROXY_IPS_ENV} is set but {TRUSTED_PROXY_HEADER_ENV} is not; declare both")
    header, _, value = raw_header.partition(",")
    header, value = header.strip(), value.strip()
    # Strip FIRST, then reject either side empty: an empty secure value would match a request
    # carrying an empty forwarded header, so any client could assert HTTPS.
    if header and not _META_HEADER.match(header):
        raise TrustedProxyError(
            f"{TRUSTED_PROXY_HEADER_ENV}: {header!r} is not a request header in Django's META form "
            "(HTTP_ followed by upper-case letters, digits and underscores, e.g. HTTP_X_FORWARDED_PROTO)"
        )
    if header == FORWARDED_FOR_META_HEADER:
        raise TrustedProxyError(
            f"{TRUSTED_PROXY_HEADER_ENV}: {header} carries the client address, not the scheme "
            "(req-tap-serving-proxy-5); name the proxy's scheme header, e.g. HTTP_X_FORWARDED_PROTO"
        )
    if not header or not value:
        raise TrustedProxyError(
            f"{TRUSTED_PROXY_HEADER_ENV} must be 'HEADER_NAME,value' with both parts non-empty after "
            f"trimming (e.g. 'HTTP_X_FORWARDED_PROTO,https'); got {raw_header!r}"
        )
    if not raw_ips:
        raise TrustedProxyError(
            f"{TRUSTED_PROXY_HEADER_ENV} is set but {TRUSTED_PROXY_IPS_ENV} is not: name the proxy's addresses, "
            "or any client could claim HTTPS"
        )
    peers = []
    for part in raw_ips.split(","):
        part = part.strip()
        try:
            network = ipaddress.ip_network(part, strict=False)
        except ValueError:
            raise TrustedProxyError(f"{TRUSTED_PROXY_IPS_ENV}: {part!r} is not an address or network") from None
        if network.prefixlen == 0:
            raise TrustedProxyError(f"{TRUSTED_PROXY_IPS_ENV}: {part!r} trusts every address; name the proxy")
        peers.append(network)
    return TrustedProxy(header=header, value=value, peers=tuple(peers))


# ---------------------------------------------------------------------------
# The trusted proxy's hop count: how many proxies stand between the client and TAP (tap#706).
# ---------------------------------------------------------------------------

#: How many proxies, counted from TAP outwards, each add one `X-Forwarded-For` entry. Required,
#: with no default: a deployment states it (0 when nothing stands in front of the artifact).
TRUSTED_PROXY_COUNT_ENV = "TAP_TRUSTED_PROXY_COUNT"
#: The one syntax the count accepts, here and in `docker/entrypoint.sh` alike: strict digits, no
#: sign, padding or leading zero.
TRUSTED_PROXY_COUNT_PATTERN = r"0|[1-9][0-9]*"


def trusted_proxy_count(proxy: TrustedProxy | None, raw: str | None = None) -> int:
    """The declared number of proxies in front of TAP (req-tap-serving-proxy-6).

    `raw` is the value to read; by default it is the environment's. Missing, malformed, or above 0
    with no trusted proxy declared, it raises: a count says whose `X-Forwarded-For` entries to read,
    so without `TAP_TRUSTED_PROXY_IPS` there is no peer it could be read from.
    """
    value = os.environ.get(TRUSTED_PROXY_COUNT_ENV, "") if raw is None else raw
    if not value:
        raise TrustedProxyError(
            f"{TRUSTED_PROXY_COUNT_ENV} is required and has no default: the number of proxies in front of "
            "TAP that each add an X-Forwarded-For entry (0 when none)"
        )
    if re.fullmatch(TRUSTED_PROXY_COUNT_PATTERN, value) is None:
        raise TrustedProxyError(
            f"{TRUSTED_PROXY_COUNT_ENV} must be digits with no sign, padding or leading zero; got {value!r}"
        )
    count = int(value)
    if count and proxy is None:
        raise TrustedProxyError(
            f"{TRUSTED_PROXY_COUNT_ENV} is {count} but no proxy is declared: set {TRUSTED_PROXY_HEADER_ENV} and "
            f"{TRUSTED_PROXY_IPS_ENV} for the proxy whose X-Forwarded-For TAP reads, or declare 0"
        )
    return count
