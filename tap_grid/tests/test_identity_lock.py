"""The identity lock is a row claim on one table, through one helper (req-grid-entity-identity-lock).

Issue# 1348 - tap: each identity lock was an advisory lock, which takes a slot in PostgreSQL's
shared lock table, so a large batch failed with "out of shared memory". Each claim is now a row
lock on ``tap_identity_lock``, taken by ``claim_identity_keys`` through the claim function.

The behavioural cases run on two real connections (``tap_grid.cascade_corpus.timing``): a holder
claims and waits for a signal, and a contender is observed blocked on it by pid through
``pg_blocking_pids``, never by a sleep. Spec: ``tap_grid/specs/spec-grid-entity.md`` → Identity
Lock Table.
"""

from __future__ import annotations

import os
import re
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from django.db import DatabaseError, OperationalError, connection, transaction
from django.test.utils import CaptureQueriesContext

from tap_grid.cascade_corpus.timing import JOIN_SECONDS, Outcome, finish, in_thread, wait_until_blocked_by
from tap_grid.edge_identity import edge_lock_key
from tap_grid.grift import grift_import
from tap_grid.identity_lock import FUNCTION, TABLE, IdentityClaimRefused, claim_identity_keys
from tap_grid.natural_key import identity_lock_key
from tap_grid.services import resolve_identity
from tap_grid.tests.test_batch_corpus_concurrency import _ref_bundle
from tap_web.models import Panel


def spec(n: int) -> pytest.MarkDecorator:
    return pytest.mark.spec(f"req-grid-entity-identity-lock-{n}")


def _keys(prefix: str, n: int) -> list[str]:
    return [f"{prefix}:{i}" for i in range(n)]


def _hash(key: str) -> int:
    with connection.cursor() as cursor:
        cursor.execute("SELECT hashtextextended(%s, 0)", [key])
        return int(cursor.fetchone()[0])


def _claimed(keys: list[str]) -> int:
    """How many of ``keys`` have a row in the table."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM public.tap_identity_lock WHERE key_hash IN (SELECT hashtextextended(k, 0) FROM unnest(%s::text[]) AS k)",
            [keys],
        )
        return int(cursor.fetchone()[0])


def _hold(keys: list[str], held: threading.Event, go: threading.Event, *, then: Callable[[], Any] | None = None) -> Any:
    """In one transaction: claim ``keys``, say so, wait for the signal, run ``then``, commit."""
    with transaction.atomic():
        claim_identity_keys(keys)
        held.set()
        if not go.wait(JOIN_SECONDS):
            raise AssertionError("the test never released the holder")
        return then() if then is not None else None


class _RolledBack(Exception):
    """Raised inside a holder to end its transaction with a rollback."""


def _roll_back() -> None:
    raise _RolledBack


def _hold_then_roll_back(keys: list[str], held: threading.Event, go: threading.Event) -> None:
    try:
        _hold(keys, held, go, then=_roll_back)
    except _RolledBack:
        return


def _claim(keys: list[str]) -> float:
    """Claim ``keys`` in a transaction of its own and commit; the seconds the claim took."""
    with transaction.atomic():
        started = time.monotonic()
        claim_identity_keys(keys)
        return time.monotonic() - started


def _start_holder(
    body: Callable[[threading.Event, threading.Event], Any],
) -> tuple[tuple[threading.Thread, Outcome], threading.Event]:
    held, go = threading.Event(), threading.Event()
    holder = in_thread(lambda: body(held, go))
    assert held.wait(JOIN_SECONDS), "the holder never claimed"
    return holder, go


def _blocked_until_released(
    contender: Callable[[], Any], body: Callable[[threading.Event, threading.Event], Any]
) -> tuple[Outcome, Outcome]:
    """The holder claims; the contender is observed blocked on it; the holder is released."""
    holder, go = _start_holder(body)
    other = in_thread(contender)
    try:
        wait_until_blocked_by(other[1], holder[1])
    finally:
        go.set()
    finish(holder, other)
    return holder[1], other[1]


def _backend_locks() -> Counter[str]:
    with connection.cursor() as cursor:
        cursor.execute("SELECT locktype FROM pg_locks WHERE pid = pg_backend_pid()")
        return Counter(row[0] for row in cursor.fetchall())


def _wal_lsn() -> int:
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_current_wal_lsn() - '0/0'::pg_lsn")
        return int(cursor.fetchone()[0])


# ---------------------------------------------------------------------------
# -1: one helper, no advisory identity lock
# ---------------------------------------------------------------------------


class TestOneHelper:
    """Only the helper's module names the table or its function at runtime; the migration that
    creates the table is excluded by path. No runtime code takes a transaction-scoped advisory
    lock: ``tap/initialize.py``'s installation lock is a session-level ``pg_advisory_lock``."""

    APP_DIRS = (
        "tap_grid",
        "tap_web",
        "tap_viz",
        "tap_api",
        "tap_boot",
        "tap_cares",
        "tap_plugins",
        "tap_auth",
        "tap_files",
        "tap",
    )
    ALLOWED = {"tap_grid/identity_lock.py", "tap_grid/migrations/0002_identity_lock.py"}
    _NAMES = re.compile(rf"\b({TABLE}|{FUNCTION})\b")
    _ADVISORY_XACT = re.compile(r"pg_advisory_xact_lock")

    def _runtime_files(self) -> Iterator[tuple[str, str]]:
        import tap_grid

        root = Path(tap_grid.__file__).resolve().parent.parent
        for app in self.APP_DIRS:
            base = root / app
            assert base.is_dir(), f"scanned app dir missing: {base}"
            # Pruned, not filtered: tests are not runtime code, and listing a specs/ directory would
            # make this a spec reader to the specs tier's audit (tap.spec_read_audit).
            for here, dirs, files in os.walk(base):
                dirs[:] = [d for d in dirs if d not in {"tests", "skills", "specs"}]
                for name in files:
                    if name.endswith(".py"):
                        path = Path(here) / name
                        yield str(path.relative_to(root)), path.read_text(encoding="utf-8")

    @spec(1)
    def test_only_the_helper_names_the_table_or_its_function(self) -> None:
        naming = {rel for rel, text in self._runtime_files() if self._NAMES.search(text)}
        assert naming == self.ALLOWED

    @spec(1)
    def test_no_runtime_code_takes_an_advisory_transaction_lock(self) -> None:
        assert [rel for rel, text in self._runtime_files() if self._ADVISORY_XACT.search(text)] == []

    @spec(1)
    def test_every_identity_path_calls_the_helper(self) -> None:
        import inspect

        from tap_grid import services
        from tap_grid.grift import importer

        # The public verbs check capabilities and delegate; these are the bodies that look up.
        for body in (services._resolve_identity, services._resolve_edge_identity, services.find_edge_by_identity):
            assert "claim_identity_keys(" in inspect.getsource(inspect.unwrap(body)), body.__name__
        assert "claim_identity_keys(" in inspect.getsource(importer._take_identity_locks)


# ---------------------------------------------------------------------------
# -3, -4, -5, -11, -12, -13: behaviour on two connections
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
class TestTwoConnections:
    @spec(3)
    def test_overlapping_keys_in_opposite_orders_do_not_deadlock(self) -> None:
        keys = _keys("opposite", 50)
        holder, contender = _blocked_until_released(
            lambda: _claim(list(reversed(keys))), lambda held, go: _hold(keys, held, go)
        )
        assert holder.error is None and contender.error is None
        assert _claimed(keys) == 50

    @spec(4)
    def test_a_re_claim_in_the_same_transaction_returns_at_once(self) -> None:
        keys = _keys("again", 10)
        with transaction.atomic():
            claim_identity_keys(keys)
            with CaptureQueriesContext(connection) as queries:
                claim_identity_keys(keys)
            assert len(queries) == 1

    @spec(4)
    def test_a_claim_is_held_to_commit(self) -> None:
        _, contender = _blocked_until_released(
            lambda: _claim(["held:commit"]), lambda held, go: _hold(["held:commit"], held, go)
        )
        assert contender.error is None

    @spec(4)
    def test_a_claim_is_held_to_rollback(self) -> None:
        _, contender = _blocked_until_released(
            lambda: _claim(["held:rollback"]), lambda held, go: _hold_then_roll_back(["held:rollback"], held, go)
        )
        assert contender.error is None

    @spec(4)
    def test_a_re_claim_in_a_rolled_back_savepoint_leaves_the_key_held(self) -> None:
        def body(held: threading.Event, go: threading.Event) -> None:
            with transaction.atomic():
                claim_identity_keys(["held:savepoint"])
                try:
                    with transaction.atomic():
                        claim_identity_keys(["held:savepoint"])
                        raise _RolledBack
                except _RolledBack:
                    pass
                held.set()
                assert go.wait(JOIN_SECONDS)

        _, contender = _blocked_until_released(lambda: _claim(["held:savepoint"]), body)
        assert contender.error is None

    @spec(5)
    @spec(11)
    def test_two_writers_of_one_new_key_exactly_one_creates(self) -> None:
        """Both reach the claim before either commits. The holder resolves, creates and commits; the
        contender, blocked on the claim, then finds the holder's row with the lookup it runs after
        its claim returns (rule 5a, under READ COMMITTED)."""
        slug = "one-new-key"
        key = identity_lock_key("panel", {"slug": slug})
        assert key is not None and _claimed([key]) == 0

        def holder(held: threading.Event, go: threading.Event) -> Any:
            with transaction.atomic():
                first = resolve_identity("panel", {"slug": slug})
                assert not first.found
                held.set()
                assert go.wait(JOIN_SECONDS)
                return grift_import(_ref_bundle(slug, "First"))

        def contender() -> Any:
            with transaction.atomic():
                return resolve_identity("panel", {"slug": slug})

        made, found = _blocked_until_released(contender, holder)
        assert made.value.success, made.value.errors
        row_id = made.value.imported_batches[0].resolved_refs["it"]
        assert found.value.found and str(found.value.entity_id) == row_id
        assert Panel.objects.filter(slug=slug).count() == 1
        assert _claimed([key]) == 1

    @spec(11)
    @pytest.mark.parametrize(
        "how", ["SET TRANSACTION ISOLATION LEVEL REPEATABLE READ", "SET TRANSACTION ISOLATION LEVEL SERIALIZABLE"]
    )
    def test_a_transaction_above_read_committed_is_refused_before_any_claim(self, how: str) -> None:
        """``SET TRANSACTION`` overrides the session's level, so only the server knows the level the
        claim runs at; the function checks it before claiming anything (PR# 1451 - tap, Copilot)."""
        keys = _keys("isolation", 5)
        with pytest.raises(DatabaseError, match="READ COMMITTED"):
            with transaction.atomic():
                # On the DB-API connection, so it is the transaction's first statement: the read
                # guard's own query would otherwise run first, and SET TRANSACTION must precede any.
                connection.ensure_connection()
                connection.connection.execute(how)
                claim_identity_keys(keys)
        assert _claimed(keys) == 0

    @spec(11)
    def test_a_session_default_above_read_committed_is_refused(self) -> None:
        keys = _keys("isolation-session", 5)
        with connection.cursor() as cursor:
            cursor.execute("SET SESSION CHARACTERISTICS AS TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        try:
            with pytest.raises(DatabaseError, match="READ COMMITTED"):
                with transaction.atomic():
                    claim_identity_keys(keys)
        finally:
            with connection.cursor() as cursor:
                cursor.execute("SET SESSION CHARACTERISTICS AS TRANSACTION ISOLATION LEVEL READ COMMITTED")
        assert _claimed(keys) == 0

    @spec(12)
    def test_a_batch_and_a_per_object_caller_in_opposing_orders_fail_cleanly(self) -> None:
        """The per-object caller claims as it goes, high hash then low; the batch claims both in one
        call. That interleaving is a real deadlock: PostgreSQL aborts one transaction whole, and the
        other commits. Each writes a marker after each claim, so a partial write would show."""
        from tap_grid.models import NaturalKeyRecipe

        lo, hi = sorted(["mixed:a", "mixed:b"], key=_hash)
        hi_held, batch_waiting = threading.Event(), threading.Event()

        def per_object() -> None:
            with transaction.atomic():
                claim_identity_keys([hi])
                NaturalKeyRecipe.objects.create(entity_type="mixed-per-object-1", fingerprint="x")
                hi_held.set()
                assert batch_waiting.wait(JOIN_SECONDS)
                claim_identity_keys([lo])
                NaturalKeyRecipe.objects.create(entity_type="mixed-per-object-2", fingerprint="x")

        def batch() -> None:
            with transaction.atomic():
                claim_identity_keys([hi, lo])
                NaturalKeyRecipe.objects.create(entity_type="mixed-batch-1", fingerprint="x")
                NaturalKeyRecipe.objects.create(entity_type="mixed-batch-2", fingerprint="x")

        first = in_thread(per_object)
        assert hi_held.wait(JOIN_SECONDS)
        second = in_thread(batch)
        wait_until_blocked_by(second[1], first[1])
        batch_waiting.set()
        for thread, _ in (first, second):
            thread.join(JOIN_SECONDS)
            assert not thread.is_alive(), "a writer hung"
        outcomes = {"per-object": first[1], "batch": second[1]}
        failed = {name for name, out in outcomes.items() if out.error is not None}
        assert len(failed) <= 1, {name: repr(out.error) for name, out in outcomes.items()}
        for name in failed:
            cause = outcomes[name].error
            assert isinstance(cause, OperationalError) and getattr(cause.__cause__, "sqlstate", None) == "40P01", repr(
                cause
            )
        for name, prefix in (("per-object", "mixed-per-object-"), ("batch", "mixed-batch-")):
            written = NaturalKeyRecipe.objects.filter(entity_type__startswith=prefix).count()
            assert written == (0 if name in failed else 2), (name, written)

    @spec(13)
    @pytest.mark.parametrize("ending", ["pg_cancel_backend", "pg_terminate_backend"])
    def test_a_waiter_survives_the_holders_loss(self, ending: str) -> None:
        slug = f"lost-{ending}"
        holding = threading.Event()

        def holder() -> None:
            with transaction.atomic():
                resolve_identity("panel", {"slug": slug})
                assert grift_import(_ref_bundle(slug, "Lost")).success
                holding.set()
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_sleep(%s)", [JOIN_SECONDS])

        def waiter() -> Any:
            with transaction.atomic():
                return resolve_identity("panel", {"slug": slug})

        held = in_thread(holder)
        assert holding.wait(JOIN_SECONDS)
        waiting = in_thread(waiter)
        wait_until_blocked_by(waiting[1], held[1])
        with connection.cursor() as cursor:
            if ending == "pg_cancel_backend":
                cursor.execute("SELECT pg_cancel_backend(%s)", [held[1].pid])
            else:
                cursor.execute("SELECT pg_terminate_backend(%s)", [held[1].pid])
        held[0].join(JOIN_SECONDS)
        assert held[1].error is not None, "the holder's statement was meant to fail"
        finish(waiting)
        assert not waiting[1].value.found
        assert Panel.objects.filter(slug=slug).count() == 0


# ---------------------------------------------------------------------------
# -6, -8, -10: structure
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestStructure:
    @spec(6)
    def test_lock_table_use_does_not_grow_with_the_batch(self) -> None:
        with transaction.atomic():
            claim_identity_keys(_keys("small", 10))
            small = _backend_locks()
            claim_identity_keys(_keys("large", 10_000))
            large = _backend_locks()
        assert small == large, (small, large)
        assert "advisory" not in large

    @spec(8)
    def test_a_claimed_row_holds_the_hash_of_the_lock_key(self) -> None:
        node_key = identity_lock_key("panel", {"slug": "hashed"})
        edge = edge_lock_key("PG_LINKS__grid_fixtures", uuid.uuid4(), uuid.uuid4(), {})
        assert node_key is not None
        with transaction.atomic():
            claim_identity_keys([node_key, edge])
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT key_hash FROM public.tap_identity_lock WHERE key_hash = ANY(%s)",
                    [[_hash(node_key), _hash(edge)]],
                )
                assert {row[0] for row in cursor.fetchall()} == {_hash(node_key), _hash(edge)}

    @spec(8)
    def test_repeated_and_none_keys_claim_exactly_the_rest(self) -> None:
        """A repeated hash is claimed once, and a ``None`` key (a hole) is skipped by the function.
        A true 64-bit collision cannot be constructed; it takes the same path as a repeated key,
        since duplicates are removed by hash, and each claim is its own statement in the loop."""
        keys = _keys("rest", 3)
        with transaction.atomic():
            claim_identity_keys([keys[0], None, keys[1], keys[0], keys[2], None])
            assert _claimed(keys) == 3

    @spec(8)
    def test_only_none_keys_send_nothing(self) -> None:
        with transaction.atomic(), CaptureQueriesContext(connection) as queries:
            claim_identity_keys([None, None])
        assert queries.captured_queries == []


@pytest.mark.django_db(transaction=True)
class TestOutsideATransaction:
    @spec(10)
    def test_a_claim_outside_a_transaction_is_refused_before_any_sql(self) -> None:
        assert not connection.in_atomic_block
        with CaptureQueriesContext(connection) as queries, pytest.raises(IdentityClaimRefused):
            claim_identity_keys(["outside"])
        assert queries.captured_queries == []
        assert _claimed(["outside"]) == 0


# ---------------------------------------------------------------------------
# -9, -14: sustained behaviour, measured with commits
# ---------------------------------------------------------------------------


def _ctids(keys: list[str]) -> dict[int, str]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT key_hash, ctid::text FROM public.tap_identity_lock WHERE key_hash IN (SELECT hashtextextended(k, 0) FROM unnest(%s::text[]) AS k)",
            [keys],
        )
        return dict(cursor.fetchall())


def _table_bytes() -> int:
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_relation_size('public.tap_identity_lock')")
        return int(cursor.fetchone()[0])


@pytest.mark.django_db(transaction=True)
class TestSustained:
    @spec(9)
    def test_committed_re_claims_do_not_grow_the_table(self, record_property: Callable[[str, object], None]) -> None:
        keys = _keys("sustained", 150_000)
        _claim(keys)
        size, ctids = _table_bytes(), _ctids(keys)
        assert len(ctids) == 150_000
        seconds = [_claim(keys) for _ in range(5)]
        record_property("re_claim_seconds_150k", [round(s, 3) for s in seconds])
        assert _table_bytes() == size
        assert _ctids(keys) == ctids

        target = _hash(keys[0])

        def nowait() -> None:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SELECT 1 FROM public.tap_identity_lock WHERE key_hash = %s FOR UPDATE NOWAIT", [target])

        holder, go = _start_holder(lambda held, go: _hold([keys[0]], held, go))
        try:
            other = in_thread(nowait)
            other[0].join(JOIN_SECONDS)
        finally:
            go.set()
        finish(holder)
        cause = other[1].error
        assert isinstance(cause, OperationalError) and getattr(cause.__cause__, "sqlstate", None) == "55P03", repr(
            cause
        )

    @spec(14)
    def test_steady_state_cost_and_disjoint_writers_do_not_wait(
        self, record_property: Callable[[str, object], None]
    ) -> None:
        shared, mine, theirs = _keys("steady-shared", 1_000), _keys("steady-a", 1_000), _keys("steady-b", 1_000)
        _claim(shared + mine + theirs)  # a populated table

        # Disjoint writers: the second commits while the first still holds.
        holder, go = _start_holder(lambda held, go: _hold(mine, held, go))
        try:
            other = in_thread(lambda: _claim(theirs))
            other[0].join(JOIN_SECONDS)
            assert other[1].done.is_set() and other[1].error is None, "a disjoint claim waited on the holder"
        finally:
            go.set()
        finish(holder)

        rounds = 20

        def repeat(keys: list[str]) -> Callable[[], list[float]]:
            return lambda: [_claim(keys) for _ in range(rounds)]

        for label, a_keys, b_keys in (("overlapping", shared, shared), ("disjoint", mine, theirs)):
            wal_before, started = _wal_lsn(), time.monotonic()
            a, b = in_thread(repeat(a_keys)), in_thread(repeat(b_keys))
            finish(a, b)
            elapsed, wal = time.monotonic() - started, _wal_lsn() - wal_before
            per_claim = 2 * rounds
            record_property(f"{label}_seconds_per_claim", round(elapsed / per_claim, 4))
            record_property(f"{label}_wal_bytes_per_claim", wal // per_claim)
