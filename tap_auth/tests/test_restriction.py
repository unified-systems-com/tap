"""The request-restriction scope and the bookkeeping marker (req-tap-cares-receiver-actor).

The receiver gate is not built yet, so these tests play its part: a test authenticator
reports a verdict (caller, delegator, client, scopes), and ``_through_receiver`` binds what the
gate will bind, the request-restriction scope and a `CallerContext` carrying the copies.
Everything after that is the real policy, write backstop, services and GRIFT importer.
"""

from __future__ import annotations

import ast
import contextlib
import logging
import os
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from tap_auth import capabilities as caps
from tap_auth import policy, restriction
from tap_auth.actors import acting_as
from tap_auth.errors import AuthzError, CapabilityDenied, UnguardedOperation
from tap_auth.middleware import CallerContextMiddleware
from tap_auth.models import Capability, User
from tap_grid import write_guard
from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
from tap_grid.service_types import WriteOperation

RECEIVER = "tests.sample"
OTHER_RECEIVER = "tests.other"
ROLE = "tests_receiver_role"
NODE_TYPE = "grid_fixtures__node"

_LEAK_CANARY = "tok-leak-canary-7c1f"


# ---------------------------------------------------------------------------
# Helpers: users and groups, a test authenticator, and the gate's bind
# ---------------------------------------------------------------------------


def _permission(capability: str) -> Permission:
    return Permission.objects.get(
        content_type=ContentType.objects.get_for_model(Capability),
        codename=caps.codename_for(capability),
    )


def _group(name: str, capabilities: set[str]) -> Group:
    group, _ = Group.objects.get_or_create(name=name)
    group.permissions.set([_permission(c) for c in capabilities])
    return group


def _user(username: str, capabilities: set[str], *, kind: str = "human") -> User:
    user = User.objects.create_user(username=username, password=None, user_kind=kind)
    user.groups.add(_group(f"g_{username}", capabilities))
    return user


def _revoke(user: User, capability: str) -> None:
    Group.objects.get(name=f"g_{user.username}").permissions.remove(_permission(capability))


@dataclass(frozen=True)
class _Verdict:
    """What an authenticator reports: the caller and, for a token, delegator, client and scopes."""

    caller: User
    delegator: User | None = None
    client: str | None = None
    scopes: frozenset[str] | None = None


class _ScopedTestAuthenticator:
    """A test authenticator that reports scopes, as the OAuth bearer authenticator will.

    Tokens map to verdicts; the token value itself never reaches the verdict.
    """

    def __init__(self) -> None:
        self._tokens: dict[str, _Verdict] = {}

    def issue(self, verdict: _Verdict) -> str:
        token = f"{_LEAK_CANARY}-{uuid.uuid4().hex}"
        self._tokens[token] = verdict
        return token

    def authenticate(self, token: str) -> _Verdict:
        return self._tokens[token]


@contextlib.contextmanager
def _through_receiver(verdict: _Verdict, *, role_bound: set[str], receiver: str = RECEIVER) -> Iterator[None]:
    """Bind what the receiver gate binds for a request: the scope and the caller context."""
    bound = restriction.RequestRestriction(
        receiver=receiver,
        caller=verdict.caller,
        role=ROLE,
        role_bound=frozenset(role_bound),
        scopes=verdict.scopes,
        delegator=verdict.delegator,
        client=verdict.client,
    )
    prior = get_caller_context()
    with restriction._bind_request_restriction(bound):
        set_caller_context(
            CallerContext(
                user=verdict.caller,
                delegator=verdict.delegator,
                client=verdict.client,
                receiver=receiver,
                scopes=verdict.scopes,
            )
        )
        try:
            yield
        finally:
            set_caller_context(prior)


def _denial(ctx: CallerContext | None, capability: str) -> CapabilityDenied:
    with pytest.raises(CapabilityDenied) as info:
        policy.authorize(ctx, capability)
    return info.value


def _create_op(name: str) -> WriteOperation:
    return WriteOperation(verb="create_node", type_slug=NODE_TYPE, payload={"name": name})


def _write(ctx: CallerContext | None, name: str) -> Any:
    from tap_grid.services import write_batch

    return write_batch([_create_op(name)], caller_context=ctx, batch_name="restriction test", batch_description="t")


def _node_named(name: str) -> bool:
    from tap_grid.models import Entity
    from tap_grid.read_guard import unguarded_read

    with unguarded_read():
        return Entity.objects.filter(name=name).exists()


def _entity_count() -> int:
    from tap_grid.models import Entity
    from tap_grid.read_guard import unguarded_read

    with unguarded_read():
        return Entity.objects.count()


ALL_LEGS = {"grid.read", "grid.write", "grid.discover", "grid.import_grift"}


@pytest.fixture
def role(db) -> Group:
    return _group(ROLE, ALL_LEGS)


@pytest.fixture
def authenticator() -> _ScopedTestAuthenticator:
    return _ScopedTestAuthenticator()


# ---------------------------------------------------------------------------
# Unbound is unchanged
# ---------------------------------------------------------------------------


def _pre_change_evaluate(ctx: CallerContext | None, capability: str) -> None:
    """`policy._evaluate` as it stood before the scope existed, verbatim, for the comparison."""
    from tap_auth.errors import InactiveActor, MissingActor, UnknownCapability

    if caps.get_capability(capability) is None:
        raise UnknownCapability(f"unknown capability: {capability!r}")
    user = ctx.user if ctx is not None else None
    if user is None:
        raise MissingActor(f"no named actor for capability {capability!r}")
    if not policy.is_actor_active(user):
        raise InactiveActor(f"actor {getattr(user, 'username', '?')!r} is inactive")
    if not policy._has_capability(user, capability):
        raise CapabilityDenied(f"actor lacks capability {capability!r}")


def _outcome(fn: Any, ctx: CallerContext | None, capability: str) -> tuple[str, str, str]:
    try:
        fn(ctx, capability)
    except AuthzError as exc:
        return (type(exc).__name__, exc.reason, str(exc))
    return ("allow", "", "")


@pytest.mark.django_db
class TestUnboundIsUnchanged:
    """With no scope and no marker, every decision, error, message and query is the old one."""

    def _actors(self) -> list[User | None]:
        admin = _user("u_admin", set())
        admin.groups.add(Group.objects.get(name="tap_admin"))
        inactive = _user("u_inactive", {"grid.read"})
        inactive.is_active = False
        inactive.save(update_fields=["is_active"])
        deactivated = _user("u_deactivated", {"grid.read"})
        deactivated.deactivated_at = timezone.now()
        deactivated.save(update_fields=["deactivated_at"])
        superuser = User.objects.create_superuser(username="u_root", password=None)
        return [
            None,
            admin,
            _user("u_none", set()),
            _user("u_some", {"grid.read", "grid.discover"}),
            _user("u_program", {"grid.write"}, kind="program"),
            inactive,
            deactivated,
            superuser,
        ]

    def test_every_actor_and_capability_decides_as_before(self, role: Group) -> None:
        assert restriction.current_restriction() is None
        assert restriction.current_bookkeeping() is None
        actors = self._actors()
        capabilities = [*caps.ALL_CAPABILITY_NAMES, "bogus.capability"]
        compared = 0
        for actor in actors:
            ctx = CallerContext(user=actor)
            for capability in capabilities:
                assert _outcome(policy._evaluate, ctx, capability) == _outcome(_pre_change_evaluate, ctx, capability)
                assert policy.can(ctx, capability) == (_outcome(_pre_change_evaluate, ctx, capability)[0] == "allow")
                compared += 1
        assert compared == len(actors) * len(capabilities)

    def test_one_query_per_check_and_the_ceiling_never_runs(self, role: Group, monkeypatch) -> None:
        def _must_not_run(*_a: Any, **_k: Any) -> None:
            raise AssertionError("the ceiling ran with no scope bound")

        monkeypatch.setattr(policy, "_evaluate_restricted", _must_not_run)
        monkeypatch.setattr(policy, "_evaluate_bookkeeping", _must_not_run)
        monkeypatch.setattr(policy, "_present_holders", _must_not_run)
        user = _user("u_q", {"grid.read"})
        ctx = CallerContext(user=user)
        ContentType.objects.get_for_model(Capability)  # warm the content-type cache, as in steady state
        for capability in ("grid.read", "grid.write"):
            with CaptureQueriesContext(connection) as queries:
                policy.can(ctx, capability)
            assert len(queries) == 1

    def test_denial_log_is_unchanged(self, role: Group, caplog) -> None:
        ctx = CallerContext(user=_user("u_log", set()))
        with caplog.at_level(logging.WARNING, logger="tap_auth.policy"), pytest.raises(CapabilityDenied):
            policy.authorize(ctx, "grid.write", operation="op")
        (record,) = [r for r in caplog.records if "[e5d9]" in r.getMessage()]
        assert set(record.message_data) == {
            "actor",
            "actor_kind",
            "capability",
            "operation",
            "resource_type",
            "resource",
            "reason",
        }

    def test_write_backstop_unbound_is_unchanged(self, role: Group) -> None:
        writer = _user("u_writer", {"grid.write", "grid.read"})
        reader = _user("u_reader", {"grid.read"})
        assert _write(CallerContext(user=writer), "unbound-ok").success
        with pytest.raises(UnguardedOperation):
            _write(CallerContext(user=reader), "unbound-refused")
        assert not _node_named("unbound-refused")


# ---------------------------------------------------------------------------
# The ceiling: every leg denies on its own
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestEachLegDeniesAlone:
    """All legs grant grid.discover; take it from exactly one, and the check is refused."""

    CAP = "grid.discover"

    def _setup(self, authenticator: _ScopedTestAuthenticator) -> tuple[_Verdict, User]:
        human = _user("human", {self.CAP, "ai.delegate"})
        agent = _user("agent", {self.CAP}, kind="program")
        verdict = authenticator.authenticate(
            authenticator.issue(
                _Verdict(caller=agent, delegator=human, client="client-1", scopes=frozenset({self.CAP}))
            )
        )
        return verdict, human

    def test_all_legs_allow(self, role: Group, authenticator) -> None:
        verdict, _ = self._setup(authenticator)
        with _through_receiver(verdict, role_bound={self.CAP}):
            policy.authorize(get_caller_context(), self.CAP)
            assert policy.can(get_caller_context(), self.CAP)

    def test_named_actor_leg(self, role: Group, authenticator) -> None:
        verdict, _ = self._setup(authenticator)
        other = _user("other", set())
        with _through_receiver(verdict, role_bound={self.CAP}):
            assert _denial(CallerContext(user=other), self.CAP).reason == "capability_denied"

    def test_original_caller_leg(self, role: Group, authenticator) -> None:
        verdict, _ = self._setup(authenticator)
        holder = _user("holder", {self.CAP})
        _revoke(verdict.caller, self.CAP)
        with _through_receiver(verdict, role_bound={self.CAP}):
            # Named actor, delegator, scopes and role all still allow; only the caller lacks it.
            assert _denial(CallerContext(user=holder), self.CAP).reason == "caller_lacks_capability"

    def test_delegator_leg(self, role: Group, authenticator) -> None:
        verdict, human = self._setup(authenticator)
        _revoke(human, self.CAP)
        with _through_receiver(verdict, role_bound={self.CAP}):
            assert _denial(get_caller_context(), self.CAP).reason == "delegator_lacks_capability"

    def test_scopes_leg(self, role: Group, authenticator) -> None:
        verdict, human = self._setup(authenticator)
        narrowed = _Verdict(verdict.caller, human, verdict.client, frozenset({"grid.read"}))
        with _through_receiver(narrowed, role_bound={self.CAP}):
            assert _denial(get_caller_context(), self.CAP).reason == "insufficient_scope"

    def test_bound_role_leg(self, role: Group, authenticator) -> None:
        verdict, _ = self._setup(authenticator)
        with _through_receiver(verdict, role_bound={"grid.read"}):
            assert _denial(get_caller_context(), self.CAP).reason == "receiver_ceiling"

    def test_present_role_leg(self, role: Group, authenticator) -> None:
        verdict, _ = self._setup(authenticator)
        role.permissions.remove(_permission(self.CAP))
        with _through_receiver(verdict, role_bound={self.CAP}):
            assert _denial(get_caller_context(), self.CAP).reason == "receiver_ceiling"

    def test_inactive_delegator_holds_nothing(self, role: Group, authenticator) -> None:
        verdict, human = self._setup(authenticator)
        human.deactivated_at = timezone.now()
        human.save(update_fields=["deactivated_at"])
        with _through_receiver(verdict, role_bound={self.CAP}):
            assert _denial(get_caller_context(), self.CAP).reason == "delegator_lacks_capability"

    def test_empty_scopes_grant_nothing(self, role: Group, authenticator) -> None:
        verdict, human = self._setup(authenticator)
        with _through_receiver(_Verdict(verdict.caller, human, "c", frozenset()), role_bound={self.CAP}):
            assert _denial(get_caller_context(), self.CAP).reason == "insufficient_scope"

    def test_denial_log_names_the_request(self, role: Group, authenticator, caplog) -> None:
        verdict, human = self._setup(authenticator)
        with (
            _through_receiver(verdict, role_bound={"grid.read"}),
            caplog.at_level(logging.WARNING, logger="tap_auth.policy"),
            pytest.raises(CapabilityDenied),
        ):
            policy.authorize(get_caller_context(), self.CAP)
        (record,) = [r for r in caplog.records if "[e5d9]" in r.getMessage()]
        assert record.message_data["receiver"] == RECEIVER
        assert record.message_data["delegator"] == human.username
        assert record.message_data["client"] == "client-1"
        assert _LEAK_CANARY not in repr(record.message_data)


# ---------------------------------------------------------------------------
# The acceptance criteria
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-receiver-actor-3")
class TestCeilingHolds:
    """req-tap-cares-receiver-actor-3."""

    def test_role_without_write_refuses_every_write(self, role: Group, authenticator) -> None:
        from tap_grid.services import create_node

        human = _user("writer_human", {"grid.write", "grid.read"})
        verdict = authenticator.authenticate(
            authenticator.issue(_Verdict(caller=human, scopes=frozenset({"grid.write", "grid.read"})))
        )
        with _through_receiver(verdict, role_bound={"grid.read", "grid.discover"}):
            ctx = get_caller_context()
            assert not policy.can(ctx, "grid.write")
            assert _denial(ctx, "grid.write").reason == "receiver_ceiling"
            # A gated service verb (tool code's path) is refused at its gate...
            with pytest.raises(CapabilityDenied):
                create_node(NODE_TYPE, {"name": "ceiling-gated"}, batch_name="b", batch_description="d")
            # ...and the write backstop refuses a write that reaches commit, explicit context or not.
            with pytest.raises(UnguardedOperation):
                _write(None, "ceiling-backstop")
            with pytest.raises(UnguardedOperation):
                _write(CallerContext(user=human), "ceiling-explicit")
        for name in ("ceiling-gated", "ceiling-backstop", "ceiling-explicit"):
            assert not _node_named(name)
        # Outside the request the same human writes as before.
        assert _write(CallerContext(user=human), "ceiling-after").success


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-receiver-actor-6")
class TestScopesCarriedEndToEnd:
    """req-tap-cares-receiver-actor-6."""

    def test_scopes_omitting_discover_deny_inside_tool_code(self, role: Group, authenticator) -> None:
        from tap_grid.services import list_node_types

        human = _user("discover_human", {"grid.discover", "grid.read"})
        token = authenticator.issue(_Verdict(caller=human, client="c", scopes=frozenset({"grid.read"})))
        with _through_receiver(authenticator.authenticate(token), role_bound={"grid.discover", "grid.read"}):
            denial = _denial(get_caller_context(), "grid.discover")
            assert denial.reason == "insufficient_scope"
            assert "grid.discover" in str(denial)
            with pytest.raises(CapabilityDenied) as info:
                list_node_types()
            assert info.value.reason == "insufficient_scope"
            assert "grid.discover" in str(info.value)
            # The scopes reach every check from the gate's bind, not from the context passed.
            with pytest.raises(CapabilityDenied):
                list_node_types(caller_context=CallerContext(user=human))
            assert policy.can(get_caller_context(), "grid.read")
        assert list_node_types(caller_context=CallerContext(user=human))


def _grift_doc(name: str) -> dict[str, Any]:
    from tap_grid.tests.test_grift import _batch_container, _batch_entity_id, _minimal_doc

    node = {
        "entity": {
            "entity_id": str(uuid.uuid4()),
            "entity_type": "panel",
            "name": name,
            "dimensions": {"tap.graph": "web"},
        },
        "node": {"name": name, "slug": name, "description": "", "view": "tap_web/panel_error.html"},
    }
    return _minimal_doc([_batch_container(_batch_entity_id(), nodes=[node])])


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-receiver-actor-7")
class TestGriftPathStillCapped:
    """req-tap-cares-receiver-actor-7: the importer rebuilds CallerContext from the actor."""

    @pytest.mark.parametrize(
        ("role_bound", "scopes"),
        [
            pytest.param({"grid.import_grift", "grid.read"}, None, id="ceiling-lacks-write"),
            pytest.param(ALL_LEGS, frozenset({"grid.import_grift", "grid.read"}), id="scopes-lack-write"),
        ],
    )
    def test_import_refused_by_backstop_and_writes_nothing(
        self, role: Group, authenticator, role_bound: set[str], scopes: frozenset[str] | None
    ) -> None:
        from tap_grid.grift import grift_import

        human = _user("grift_human", ALL_LEGS)
        name = f"grift-capped-{uuid.uuid4().hex[:8]}"
        verdict = authenticator.authenticate(authenticator.issue(_Verdict(caller=human, scopes=scopes)))
        rows_before = _entity_count()
        with _through_receiver(verdict, role_bound=role_bound):
            # The importer's own gate (grid.import_grift) passes; the write backstop refuses.
            assert policy.can(get_caller_context(), "grid.import_grift")
            try:
                result = grift_import(_grift_doc(name))
            except UnguardedOperation:
                pass
            else:
                assert not result.success
        assert not _node_named(name)
        assert _entity_count() == rows_before  # no node, no batch row, nothing
        # The same import outside the request succeeds: the refusal was the ceiling's.
        assert grift_import(_grift_doc(name), actor=human).success


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-receiver-actor-9")
class TestNoWideningByReconstruction:
    """req-tap-cares-receiver-actor-9."""

    def test_rebuilt_explicit_and_acting_as_contexts_never_widen(self, role: Group, authenticator) -> None:
        from tap_grid.services import create_node

        caller = _user("plain_caller", {"grid.read"})  # a plain TAP user: no delegator, no scopes
        helper = _user("helper", ALL_LEGS, kind="program")  # holds grid.write, which the role grants
        verdict = authenticator.authenticate(authenticator.issue(_Verdict(caller=caller)))
        with _through_receiver(verdict, role_bound=ALL_LEGS):
            for ctx in (CallerContext(user=helper), CallerContext(user=helper, batch_id=str(uuid.uuid7()))):
                assert not policy.can(ctx, "grid.write")
                assert _denial(ctx, "grid.write").reason == "caller_lacks_capability"
            with pytest.raises(CapabilityDenied):
                create_node(NODE_TYPE, {"name": "widen-explicit"}, caller_context=CallerContext(user=helper))
            with acting_as(helper):
                assert not policy.can(get_caller_context(), "grid.write")
                with pytest.raises(UnguardedOperation):
                    _write(None, "widen-acting-as")
            # A context rebuilt for the same caller is no wider either.
            assert not policy.can(CallerContext(user=caller), "grid.write")
            assert policy.can(CallerContext(user=helper), "grid.read")
        assert not _node_named("widen-explicit")
        assert not _node_named("widen-acting-as")
        assert policy.can(CallerContext(user=helper), "grid.write")


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-receiver-actor-10")
class TestHumansLossAppliesAtOnce:
    """req-tap-cares-receiver-actor-10, and role removals applying with no reload."""

    def test_delegator_loss_mid_request(self, role: Group, authenticator) -> None:
        human = _user("losing_human", {"grid.discover", "ai.delegate"})
        agent = _user("losing_agent", {"grid.discover"}, kind="program")
        bystander = _user("bystander", {"grid.discover"})
        token = authenticator.issue(
            _Verdict(caller=agent, delegator=human, client="c", scopes=frozenset({"grid.discover"}))
        )
        with _through_receiver(authenticator.authenticate(token), role_bound={"grid.discover"}):
            assert policy.can(get_caller_context(), "grid.discover")
            _revoke(human, "grid.discover")
            assert _denial(get_caller_context(), "grid.discover").reason == "delegator_lacks_capability"
            assert _denial(CallerContext(user=bystander), "grid.discover").reason == "delegator_lacks_capability"
        # The next request with the same token is refused too: nothing was cached.
        with _through_receiver(authenticator.authenticate(token), role_bound={"grid.discover"}):
            assert not policy.can(get_caller_context(), "grid.discover")

    def test_role_removal_applies_at_once_and_addition_waits(self, role: Group, authenticator) -> None:
        human = _user("role_human", ALL_LEGS | {"grid.reconcile"})
        verdict = authenticator.authenticate(authenticator.issue(_Verdict(caller=human)))
        with _through_receiver(verdict, role_bound=ALL_LEGS):
            assert policy.can(get_caller_context(), "grid.read")
            role.permissions.remove(_permission("grid.read"))
            assert _denial(get_caller_context(), "grid.read").reason == "receiver_ceiling"
            role.permissions.add(_permission("grid.reconcile"))
            assert _denial(get_caller_context(), "grid.reconcile").reason == "receiver_ceiling"


# ---------------------------------------------------------------------------
# The bookkeeping marker
# ---------------------------------------------------------------------------


@pytest.fixture
def own_rows(monkeypatch) -> Iterator[None]:
    """Register a test own-rows predicate: a receiver's own rows are nodes named '<receiver>:...'."""
    monkeypatch.setattr(write_guard, "_bookkeeping_rows_predicate", None)

    def _predicate(receiver: str, operations: tuple[Any, ...]) -> bool:
        return all(
            op.verb == "create_node" and str(op.payload.get("name", "")).startswith(f"{receiver}:") for op in operations
        )

    write_guard.register_bookkeeping_rows_predicate(_predicate)
    yield


@pytest.mark.django_db
class TestBookkeepingMarker:
    """req-tap-cares-receiver-actor-5, the policy half and the registration hook."""

    def _actor(self) -> User:
        return _user(
            "tap_cares.receiver.tests.sample", {"cares.record_receptions", "grid.read", "grid.write"}, kind="program"
        )

    def test_only_record_receptions(self, role: Group) -> None:
        actor = self._actor()
        ctx = CallerContext(user=actor)
        assert policy.can(ctx, "grid.write")  # outside the marker the marker changes nothing
        with restriction._bind_bookkeeping(restriction.BookkeepingMarker(receiver=RECEIVER, actor=actor)):
            assert policy.can(ctx, "cares.record_receptions")
            for capability in ("grid.read", "grid.write", "grid.delete"):
                assert _denial(ctx, capability).reason == "bookkeeping_only"
            # A grid read outside the write pipeline's own scope is refused by the read backstop.
            from tap_auth.enforcement import assert_read_authorized

            with pytest.raises(UnguardedOperation):
                assert_read_authorized(ctx)
            # Another actor is untouched by the marker.
            other = _user("other_actor", {"grid.read"})
            assert policy.can(CallerContext(user=other), "grid.read")

    def test_marker_for_another_receiver_inside_a_request_is_refused(self, role: Group) -> None:
        actor = self._actor()
        human = _user("req_human", ALL_LEGS)
        with (
            _through_receiver(_Verdict(caller=human), role_bound=ALL_LEGS, receiver=RECEIVER),
            restriction._bind_bookkeeping(restriction.BookkeepingMarker(receiver=OTHER_RECEIVER, actor=actor)),
        ):
            assert _denial(CallerContext(user=actor), "cares.record_receptions").reason == "bookkeeping_other_receiver"
        with (
            _through_receiver(_Verdict(caller=human), role_bound=ALL_LEGS, receiver=RECEIVER),
            restriction._bind_bookkeeping(restriction.BookkeepingMarker(receiver=RECEIVER, actor=actor)),
        ):
            # Its own receiver's bookkeeping inside its own request passes, and is not under the ceiling.
            assert policy.can(CallerContext(user=actor), "cares.record_receptions")

    def test_write_backstop_accepts_own_rows_only(self, role: Group, own_rows) -> None:
        actor = self._actor()
        ctx = CallerContext(user=actor)
        with restriction._bind_bookkeeping(restriction.BookkeepingMarker(receiver=RECEIVER, actor=actor)):
            assert _write(ctx, f"{RECEIVER}:health").success
            with pytest.raises(UnguardedOperation):
                _write(ctx, f"{OTHER_RECEIVER}:health")
            with pytest.raises(UnguardedOperation):
                _write(ctx, "any-other-node")
        assert _node_named(f"{RECEIVER}:health")
        assert not _node_named(f"{OTHER_RECEIVER}:health")
        assert not _node_named("any-other-node")

    def test_no_predicate_refuses_every_bookkeeping_write(self, role: Group, monkeypatch) -> None:
        monkeypatch.setattr(write_guard, "_bookkeeping_rows_predicate", None)
        actor = self._actor()
        with (
            restriction._bind_bookkeeping(restriction.BookkeepingMarker(receiver=RECEIVER, actor=actor)),
            pytest.raises(UnguardedOperation),
        ):
            _write(CallerContext(user=actor), f"{RECEIVER}:health")

    def test_actor_without_record_receptions_is_refused(self, role: Group, own_rows) -> None:
        actor = _user("tap_cares.receiver.tests.bare", {"grid.write"}, kind="program")
        with (
            restriction._bind_bookkeeping(restriction.BookkeepingMarker(receiver=RECEIVER, actor=actor)),
            pytest.raises(UnguardedOperation),
        ):
            _write(CallerContext(user=actor), f"{RECEIVER}:health")

    def test_registration_hook(self, monkeypatch) -> None:
        monkeypatch.setattr(write_guard, "_bookkeeping_rows_predicate", None)

        def _first(_r: str, _o: tuple[Any, ...]) -> bool:
            return True

        def _second(_r: str, _o: tuple[Any, ...]) -> bool:
            return True

        def _raises(_r: str, _o: tuple[Any, ...]) -> bool:
            raise ValueError("boom")

        assert not write_guard.bookkeeping_rows_permitted(RECEIVER, [object()])  # none registered
        write_guard.register_bookkeeping_rows_predicate(_first)
        write_guard.register_bookkeeping_rows_predicate(_first)  # the same one again: a no-op
        with pytest.raises(RuntimeError):
            write_guard.register_bookkeeping_rows_predicate(_second)
        assert write_guard.bookkeeping_rows_permitted(RECEIVER, [object()])
        assert not write_guard.bookkeeping_rows_permitted(RECEIVER, [])  # no operations, no own rows
        monkeypatch.setattr(write_guard, "_bookkeeping_rows_predicate", _raises)
        assert not write_guard.bookkeeping_rows_permitted(RECEIVER, [object()])


# ---------------------------------------------------------------------------
# Who may bind: the public surface reads, and only the allowed modules name a binder
# ---------------------------------------------------------------------------

_BINDERS = {"_bind_request_restriction", "_bind_bookkeeping", "_restriction", "_bookkeeping"}
# The modules allowed to name a binder. The receiver gate (for the scope) and tap_cares'
# bookkeeping context manager (for the marker) join this set when they land.
_ALLOWED_BINDER_MODULES = {"tap_auth/restriction.py"}


def _binder_references(tree: ast.AST) -> list[int]:
    """Lines that import a binder from tap_auth.restriction, or read one off a name bound to it."""
    aliases: set[str] = set()
    lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "tap_auth.restriction":
            lines.extend(node.lineno for a in node.names if a.name in _BINDERS or a.name == "*")
        elif isinstance(node, ast.ImportFrom) and node.module == "tap_auth":
            aliases.update(a.asname or a.name for a in node.names if a.name == "restriction")
        elif isinstance(node, ast.Import):
            aliases.update(a.asname or a.name for a in node.names if a.name == "tap_auth.restriction")
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in _BINDERS:
            base = ast.unparse(node.value)
            if base in aliases or base.endswith("restriction"):
                lines.append(node.lineno)
    return lines


class TestOnlyTheGateBinds:
    def test_public_surface_only_reads(self) -> None:
        public = {n for n in vars(restriction) if not n.startswith("_")} - {"annotations"}
        public -= {"contextlib", "contextvars", "dataclass", "Iterator", "TYPE_CHECKING", "Any"}
        assert public == set(restriction.__all__)
        assert set(restriction.__all__) == {
            "BookkeepingMarker",
            "RequestRestriction",
            "bookkeeping_for",
            "current_bookkeeping",
            "current_restriction",
        }

    def test_setters_are_only_inside_the_private_binders(self) -> None:
        tree = ast.parse(Path(restriction.__file__).read_text())
        setters: list[str] = []
        for fn in ast.walk(tree):
            if not isinstance(fn, ast.FunctionDef):
                continue
            for node in ast.walk(fn):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "set"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id in {"_restriction", "_bookkeeping"}
                ):
                    setters.append(fn.name)
        assert sorted(setters) == ["_bind_bookkeeping", "_bind_request_restriction"]

    def test_no_module_outside_the_allowed_names_a_binder(self) -> None:
        """Every first-party module: none imports a binder from, or reads one off, tap_auth.restriction."""
        root = Path(restriction.__file__).resolve().parents[1]
        offenders: list[str] = []
        scanned = 0
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [
                d for d in dirnames if not d.startswith((".", "_dev-plugins", "node_modules", "__pycache__"))
            ]
            for filename in filenames:
                if not filename.endswith(".py"):
                    continue
                path = Path(dirpath) / filename
                rel = path.relative_to(root).as_posix()
                if "/tests/" in f"/{rel}" or rel in _ALLOWED_BINDER_MODULES:
                    continue
                source = path.read_text(encoding="utf-8", errors="replace")
                scanned += 1
                if "restriction" not in source or not any(name in source for name in _BINDERS):
                    continue
                offenders.extend(f"{rel}:{line}" for line in _binder_references(ast.parse(source)))
        assert scanned > 100  # the walk saw the codebase
        assert offenders == []

    def test_the_scan_sees_a_planted_reference(self) -> None:
        planted = (
            "from tap_auth import restriction as r\n"
            "from tap_auth.restriction import _bind_request_restriction\n"
            "import tap_auth.restriction\n"
            "r._bind_bookkeeping(None)\n"
            "tap_auth.restriction._restriction.set(None)\n"
        )
        assert sorted(_binder_references(ast.parse(planted))) == [2, 4, 5]

    def test_a_bound_scope_cannot_be_replaced_or_nested(self) -> None:
        bound = restriction.RequestRestriction(receiver=RECEIVER, caller=None, role=ROLE, role_bound=frozenset())  # type: ignore[arg-type]
        with restriction._bind_request_restriction(bound):
            with pytest.raises(RuntimeError), restriction._bind_request_restriction(bound):
                pass
            assert restriction.current_restriction() is bound
        assert restriction.current_restriction() is None


# ---------------------------------------------------------------------------
# CallerContext and the middleware
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestMiddlewareLeavesTheGateAlone:
    def _run(self, user: Any) -> CallerContext | None:
        seen: list[CallerContext | None] = []

        def _view(_request: Any) -> Any:
            seen.append(get_caller_context())
            return "response"

        request = RequestFactory().get("/r/tests/sample")
        request.user = user
        CallerContextMiddleware(_view)(request)
        return seen[0]

    def test_gate_binding_survives(self, role: Group, authenticator) -> None:
        human = _user("mw_human", {"grid.read"})
        agent = _user("mw_agent", {"grid.read"}, kind="program")
        verdict = authenticator.authenticate(
            authenticator.issue(_Verdict(caller=agent, delegator=human, client="c", scopes=frozenset({"grid.read"})))
        )
        with _through_receiver(verdict, role_bound={"grid.read"}):
            gate_ctx = get_caller_context()
            seen = self._run(agent)
        assert seen is gate_ctx
        assert seen is not None
        assert (seen.delegator, seen.client, seen.receiver, seen.scopes) == (
            human,
            "c",
            RECEIVER,
            frozenset({"grid.read"}),
        )

    def test_unbound_request_binds_from_request_user_as_before(self, role: Group) -> None:
        user = _user("mw_plain", {"grid.read"})
        seen = self._run(user)
        assert seen == CallerContext(user=user)
        assert (seen.delegator, seen.client, seen.receiver, seen.scopes) == (None, None, None, None)
