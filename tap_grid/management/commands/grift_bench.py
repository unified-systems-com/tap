"""Time a synthetic GRIFT load through the importer and count its database work (Issue# 1443 - tap).

Usage:
    docker compose exec web uv run --no-sync python manage.py grift_bench --hosts 200 --detections 20 --out <dir>
    docker compose exec web uv run --no-sync python manage.py grift_bench --hosts 50 --out "$HOME/grift-bench"

The core benchmark for ``req-grid-service-batch-setbased`` rule 14 and ``req-grid-import-grift-setresolve``
(ruled make-it-fast Q93c: it ships in tap and needs no domain plugin). It builds documents in the shape a
scanner collector writes and imports each through :func:`tap_grid.grift.grift_import` as the collector
actor, twice: a first load onto rows that do not exist, then the same objects again under new batches, the
re-observation case.

The shape is the Qualys load's (Issue# 1443 - tap), on the ``grid_fixtures`` vocabulary every core tier
installs:

- a shared batch of ``--qids`` records (``grid_fixtures__node``), which later batches name by key;
- then batches of hosts, each host a ``grid_fixtures__node`` with ``--detections`` detections
  (``grid_fixtures__leaf``), every node named by ``ref``;
- a ``PG_LINKS__grid_fixtures`` ref edge from each host to each of its detections, and one from each
  detection to its record, whose target is named by type and natural key.

The fixture types declare no natural key and the edge type no identity, so for the length of the run the
command declares them, as the core identity suites do: both node types are found again by ``kind`` (an
indexed column), and the edge type by its plain key. Nothing is declared after it returns.

Every statement is counted by a connection execute wrapper and bucketed by its normalised shape. The
result, one entry per load, is written to ``<out>/grift-bench-h<hosts>.json``: wall time, time inside SQL,
the Python time that leaves, the statement count, the rows written, the batches by engine, and the peak
resident memory.

``--one-batch`` puts the whole load, records and hosts, in one batch, so it imports in one batch
transaction: the identity lock's hit condition (``req-grid-entity-identity-lock-7``, Issue# 1348 - tap),
run against a server started at ``max_locks_per_transaction=64``. Each load then also records the WAL it
wrote, the most rows ``pg_locks`` showed for the importing backend at once, by lock type, and, with
``--probe-wait``, how long a second connection claiming one of the load's identities waited for it.
"""

from __future__ import annotations

import cProfile
import io
import json
import pstats
import re
import resource
import threading
import time
import uuid
from collections import Counter, defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import OperationalError, connection, transaction

NODE_TYPE = "grid_fixtures__node"
LEAF_TYPE = "grid_fixtures__leaf"
EDGE_TYPE = "PG_LINKS__grid_fixtures"
#: Identity keys per batch, as the Qualys collector chunks a run (``CHUNK_KEYS`` in qualys-tap's decompose):
#: a whole host rides in one batch, and hosts are added while the batch stays within this many keys.
KEYS_PER_BATCH = 2000

_NUM = re.compile(r"\b\d+\b")
_STR = re.compile(r"'(?:[^']|'')*'")
_IN = re.compile(r"\((?:%s, )*%s\)")


def _shape(sql: str) -> str:
    return re.sub(r"\s+", " ", _IN.sub("(%s…)", _NUM.sub("N", _STR.sub("'…'", sql))))[:160]


class _Counted:
    """A connection execute wrapper: every statement counted and timed by its shape."""

    def __init__(self) -> None:
        self.count: Counter[str] = Counter()
        self.seconds: defaultdict[str, float] = defaultdict(float)

    def __call__(self, execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        started = time.perf_counter()
        try:
            return execute(sql, params, many, context)
        finally:
            key = _shape(sql)
            self.count[key] += 1
            self.seconds[key] += time.perf_counter() - started


@contextmanager
def _declared() -> Iterator[None]:
    """The fixture types found again by ``kind`` and the edge by its plain key, for this run only."""
    from tap_grid.edge_identity import _edge_identity_registry, get_edge_identity, register_edge_identity
    from tap_grid.registry import get_model_class

    models: list[Any] = [get_model_class(NODE_TYPE), get_model_class(LEAF_TYPE)]
    before = [model.__dict__.get("NATURAL_KEY") for model in models]
    identities = _edge_identity_registry.all()
    for model in models:
        model.NATURAL_KEY = ("kind",)
    if get_edge_identity(EDGE_TYPE) is None:
        register_edge_identity(EDGE_TYPE, {"discriminators": []})
    try:
        yield
    finally:
        for model, declared in zip(models, before, strict=True):
            if declared is None:
                del model.NATURAL_KEY
            else:
                model.NATURAL_KEY = declared
        _edge_identity_registry._reset_for_testing(identities)


def _node(entity_type: str, ref: str, kind: str) -> dict[str, Any]:
    return {
        "entity": {"ref": ref, "entity_type": entity_type, "name": kind, "dimensions": {}},
        "node": {"name": kind, "kind": kind, "description": "", "severity_score": 3, "is_open": True},
    }


def _edge(ref: str, endpoints: dict[str, Any]) -> dict[str, Any]:
    return {
        "entity": {"ref": ref, "entity_type": "edge", "name": EDGE_TYPE, "dimensions": {}},
        "edge": {"edge_type": EDGE_TYPE, "properties": {}, **endpoints},
    }


def _document(tag: str, label: str, nodes: list[dict[str, Any]], edges: list[dict[str, Any]]) -> dict[str, Any]:
    from tap_grid.grift.upgrade import build_header

    document: dict[str, Any] = {
        "metadata": {},
        "_reserved": {},
        "batches": [
            {
                "batch_entity": {
                    "entity_id": str(uuid.uuid7()),
                    "entity_type": "batch",
                    "name": label,
                    "dimensions": {},
                },
                "batch_node": {"name": label, "description": "", "source": f"grift_bench:{tag}", "metadata": {}},
                "nodes": nodes,
                "edges": edges,
            }
        ],
    }
    document["metadata"] = build_header(document)
    return document


def build_documents(
    tag: str, hosts: int, detections: int, qids: int, *, one_batch: bool = False
) -> list[dict[str, Any]]:
    """The load as a sequence of one-batch documents: the shared records first, then the hosts.

    With ``one_batch`` the records and every host ride in one document of one batch.
    """
    shared = [_node(NODE_TYPE, f"q{q}", f"{tag}-q-{q}") for q in range(qids)]
    documents = [_document(tag, "records", shared, [])]
    per_host = 1 + 3 * detections  # the host, its detections, and two edges each
    hosts_per_batch = hosts if one_batch else max(1, KEYS_PER_BATCH // per_host)
    for start in range(0, hosts, hosts_per_batch):
        nodes: list[dict[str, Any]] = []
        edges: list[dict[str, Any]] = []
        for h in range(start, min(start + hosts_per_batch, hosts)):
            nodes.append(_node(NODE_TYPE, f"h{h}", f"{tag}-h-{h}"))
            for d in range(detections):
                ref = f"d{h}-{d}"
                record = {"entity_type": NODE_TYPE, "key": {"kind": f"{tag}-q-{(h * 7 + d * 13) % qids}"}}
                nodes.append(_node(LEAF_TYPE, ref, f"{tag}-d-{h}-{d}"))
                edges.append(_edge(f"e-h-{ref}", {"from_ref": f"h{h}", "to_ref": ref}))
                edges.append(_edge(f"e-q-{ref}", {"from_ref": ref, "to_key": record}))
        documents.append(_document(tag, f"hosts {start}+", nodes, edges))
    if one_batch:
        (records, whole) = documents
        whole["batches"][0]["nodes"][:0] = records["batches"][0]["nodes"]
        whole["batches"][0]["batch_node"]["name"] = whole["batches"][0]["batch_entity"]["name"] = "one batch"
        from tap_grid.grift.upgrade import build_header

        whole["metadata"] = build_header(whole)
        return [whole]
    return documents


def probe_key(tag: str) -> str:
    """The identity key of the load's first host, which its batch claims up front and holds to commit."""
    from tap_grid.natural_key import identity_lock_key

    key = identity_lock_key(NODE_TYPE, {"kind": f"{tag}-h-0"})
    if key is None:
        raise CommandError(f"{NODE_TYPE} has no identity key to probe")
    return key


class _Watch:
    """A second connection that samples the importer's lock-table use and, if asked, times a waiter.

    Every ``interval`` seconds it reads the importing backend's ``pg_locks`` rows by lock type and keeps
    the largest count of each. With ``probe`` it also tries, under a short ``lock_timeout``, to claim that
    key; once the claim is found held, it claims again without a timeout and records how long it waited.
    Each probe transaction rolls back, so it writes nothing.
    """

    def __init__(self, pid: int, probe: str | None, interval: float = 0.2) -> None:
        self.pid, self.probe, self.interval = pid, probe, interval
        self.peak: Counter[str] = Counter()
        self.waited_s: float | None = None
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _sample(self, cursor: Any) -> None:
        cursor.execute("SELECT locktype, count(*) FROM pg_locks WHERE pid = %s GROUP BY locktype", [self.pid])
        for locktype, n in cursor.fetchall():
            self.peak[locktype] = max(self.peak[locktype], n)

    def _try_probe(self) -> None:
        from tap_grid.identity_lock import claim_identity_keys

        try:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '50ms'")
                claim_identity_keys([self.probe])
                transaction.set_rollback(True)
        except OperationalError:  # held: now wait it out, and time it
            started = time.perf_counter()
            with transaction.atomic():
                claim_identity_keys([self.probe])
                self.waited_s = round(time.perf_counter() - started, 3)
                transaction.set_rollback(True)

    def _run(self) -> None:
        try:
            while not self.stop.is_set():
                with connection.cursor() as cursor:
                    self._sample(cursor)
                if self.probe is not None and self.waited_s is None:
                    self._try_probe()
                self.stop.wait(self.interval)
        finally:
            connection.close()

    def __enter__(self) -> _Watch:
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop.set()
        self.thread.join(timeout=60)


def _wal_bytes() -> int:
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_current_wal_lsn() - '0/0'::pg_lsn")
        return int(cursor.fetchone()[0])


def _peak_rss_mb() -> float:
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)


def load(
    documents: list[dict[str, Any]], label: str, *, actor: Any, out: Path, profile: bool, probe: str | None = None
) -> dict[str, Any]:
    """Import every document in order and say what it cost."""
    from tap_grid.grift import grift_import

    counted = _Counted()
    profiler = cProfile.Profile()
    rows = 0
    engines: Counter[str] = Counter()
    error = None
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_backend_pid()")
        (pid,) = cursor.fetchone()
    wal_before = _wal_bytes()
    started = time.perf_counter()
    with _Watch(pid, probe) as watch, connection.execute_wrapper(counted):
        if profile:
            profiler.enable()
        try:
            for document in documents:
                result = grift_import(  # TAP-AUTHZ-COV: operator-run bench as the collector; grift_import gates itself
                    document, actor=actor, dangling_edge_mode="strict"
                )
                if not result.success:
                    error = "; ".join(f"{e.code} at {e.path}: {e.message}" for e in result.errors[:3])[:600]
                    break
                for batch in result.imported_batches:
                    rows += batch.nodes_imported + batch.edges_imported
                    engines[str(getattr(batch, "engine", None) or "per_operation")] += 1
        finally:
            if profile:
                profiler.disable()
    wall = time.perf_counter() - started
    wal = _wal_bytes() - wal_before
    sql = sum(counted.seconds.values())
    statements = sum(counted.count.values())
    if profile:
        stats = io.StringIO()
        pstats.Stats(profiler, stream=stats).sort_stats("cumulative").print_stats(60)
        (out / f"{label}.pstats.txt").write_text(stats.getvalue())
        profiler.dump_stats(str(out / f"{label}.prof"))
    top = sorted(counted.count.items(), key=lambda kv: -counted.seconds[kv[0]])[:40]
    return {
        "label": label,
        "rows": rows,
        "batches": len(documents),
        "engines": dict(engines),
        "wall_s": round(wall, 2),
        "sql_s": round(sql, 2),
        "python_s": round(wall - sql, 2),
        "statements": statements,
        "statements_per_row": round(statements / rows, 2) if rows else None,
        "ms_per_row": round(1000 * wall / rows, 3) if rows else None,
        "peak_rss_mb": _peak_rss_mb(),
        "wal_mb": round(wal / 2**20, 1),
        "peak_pg_locks": dict(sorted(watch.peak.items())),
        "probe_waited_s": watch.waited_s,
        "max_locks_per_transaction": _setting("max_locks_per_transaction"),
        "error": error,
        "top_by_time": [{"n": n, "s": round(counted.seconds[k], 3), "sql": k} for k, n in top],
    }


def _setting(name: str) -> str:
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_setting(%s)", [name])
        return str(cursor.fetchone()[0])


class Command(BaseCommand):
    help = "Time a synthetic GRIFT load (a first load, then a re-observation) and count its statements."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--hosts", type=int, default=200, help="Hosts to load (default 200).")
        parser.add_argument("--detections", type=int, default=20, help="Detections per host (default 20).")
        parser.add_argument("--qids", type=int, default=200, help="Shared records detections point at (default 200).")
        parser.add_argument(
            "--out",
            required=True,
            help="Directory the JSON result is written to. No default: a shared temporary directory is not a safe one.",
        )
        parser.add_argument(
            "--tag", default=None, help="Prefix for every key; a fresh one by default, so runs never meet."
        )
        parser.add_argument("--profile", action="store_true", help="Also write a cProfile of each load.")
        parser.add_argument(
            "--one-batch", action="store_true", help="Import the whole load as one batch, in one batch transaction."
        )
        parser.add_argument(
            "--probe-wait",
            action="store_true",
            help="Time how long a second connection claiming one of the load's identities waits for it.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        from tap_auth.actors import COLLECTOR, get_builtin_actor

        for name in ("hosts", "detections", "qids"):
            if options[name] < 1:
                raise CommandError(f"--{name} must be at least 1.")
        out = Path(options["out"])
        out.mkdir(parents=True, exist_ok=True)
        tag = options["tag"] or f"bench-{uuid.uuid4().hex[:8]}"
        actor = get_builtin_actor(COLLECTOR)
        hosts = options["hosts"]
        results = []
        with _declared():
            for label in ("first", "again"):
                documents = build_documents(
                    tag, hosts, options["detections"], options["qids"], one_batch=options["one_batch"]
                )
                probe = probe_key(tag) if options["probe_wait"] else None
                results.append(
                    load(documents, f"h{hosts}-{label}", actor=actor, out=out, profile=options["profile"], probe=probe)
                )
        target = out / f"grift-bench-h{hosts}.json"
        target.write_text(
            json.dumps(
                {"tag": tag, **{k: options[k] for k in ("hosts", "detections", "qids")}, "loads": results}, indent=2
            )
        )
        for result in results:
            self.stdout.write(
                f"{result['label']}: {result['rows']} rows in {result['wall_s']} s "
                f"({result['sql_s']} s SQL, {result['python_s']} s Python), {result['statements']} statements "
                f"({result['statements_per_row']}/row), engines {result['engines']}, peak {result['peak_rss_mb']} MB, "
                f"WAL {result['wal_mb']} MB, peak pg_locks {result['peak_pg_locks']}, probe waited "
                f"{result['probe_waited_s']} s, max_locks_per_transaction {result['max_locks_per_transaction']}"
                + (f"; FAILED: {result['error']}" if result["error"] else "")
            )
        self.stdout.write(f"wrote {target}")
