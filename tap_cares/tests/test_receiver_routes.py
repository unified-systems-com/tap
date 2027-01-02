"""What tap_cares keeps of receivers now that they are tap_api routes (ruling l1, tap#1766).

Spec: tap_cares/specs/spec-tap-cares-receiver.md. The switched mounts are stand-in apps resolved by
tap_api's own resolver (``tap_api.mounts.resolve_mounts``), so these tests need no plugin: one route with
settings, one with none, one with no settings hook at all, and a session-only one.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from ninja import Router

from tap_api import mounts as mounts_module
from tap_auth.ninja_auth import SESSION, Accepts

WITH_SETTINGS = "routefix"
NO_SETTINGS = "plainroutefix"
NO_HOOK = "nohookfix"
SESSION_ONLY = "sessionfix"


class _RouteSettings:
    """A route's settings declaration, collector-style (req-tap-api-route-switch-5)."""

    CONFIG_SCHEMA: dict[str, Any] = {
        "$id": "https://tap.example/tap_cares/tests/routefix.schema.json",
        "type": "object",
        "properties": {"allowed_origins": {"type": "array", "items": {"type": "string"}}},
        "required": ["allowed_origins"],
        "additionalProperties": False,
    }
    CONFIG_SCHEMA_VERSION = 1


def _router(auth: Any) -> Router:
    router = Router()

    @router.post("/thing", auth=auth)
    def thing(request: Any) -> dict[str, str]:
        return {}

    return router


def _app(label: str, *, auth: Any, settings: Any = "absent") -> Any:
    router = _router(auth)
    fields: dict[str, Any] = {
        "label": label,
        "name": f"fixtures.{label}",
        "verbose_name": label.title(),
        "get_api_router": lambda: router,
        "api_route_preflight": lambda: [],
    }
    if settings != "absent":
        fields["api_route_settings"] = lambda: settings
    return SimpleNamespace(**fields)


BEARER_ONLY = Accepts("oauth_bearer")


def _mounts(*apps: Any) -> list[Any]:
    return mounts_module.resolve_mounts(apps)


@pytest.fixture
def routes(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[Any]]:
    """A route with settings, one declaring none, and a session-only one (which has no switch)."""
    found = _mounts(
        _app(WITH_SETTINGS, auth=BEARER_ONLY, settings=_RouteSettings),
        _app(NO_SETTINGS, auth=BEARER_ONLY, settings=None),
        _app(SESSION_ONLY, auth=SESSION),
    )
    monkeypatch.setattr(mounts_module, "installed_mounts", lambda: list(found))
    yield found


def _reconcile() -> dict[str, int]:
    from tap_auth import sync
    from tap_cares.receivers.nodes import reconcile_receiver_nodes

    sync.sync_auth()
    return reconcile_receiver_nodes()


def _configure(label: str, settings: dict[str, Any]) -> Any:
    from tap_auth.actors import BOOTLOADER, acting_as, get_builtin_actor
    from tap_cares.services.run_configuration import create_run_configuration

    with acting_as(get_builtin_actor(BOOTLOADER)):
        return create_run_configuration(component=label, name=f"{label} settings", settings=settings)


# --- the settings declaration -----------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-receiver-settings-1")
def test_a_switched_mount_with_no_settings_hook_refuses(monkeypatch: pytest.MonkeyPatch, db: Any) -> None:
    from tap_cares.receivers.nodes import RouteSettingsError, reconcile_receiver_nodes

    found = _mounts(_app(NO_HOOK, auth=BEARER_ONLY))
    monkeypatch.setattr(mounts_module, "installed_mounts", lambda: list(found))
    with pytest.raises(RouteSettingsError, match="api_route_settings"):
        reconcile_receiver_nodes()


@pytest.mark.spec("req-tap-cares-receiver-settings-1")
def test_the_declaration_is_none_or_checked(routes: list[Any]) -> None:
    from tap_cares.receivers.nodes import RouteSettingsError, declaration_of, route_declaration

    assert route_declaration(NO_SETTINGS) is None
    declaration = route_declaration(WITH_SETTINGS)
    assert declaration.configurable and declaration.schema_version == 1
    with pytest.raises(LookupError):
        route_declaration(SESSION_ONLY)  # session-only: no switch, no node, no settings

    class _NoVersion:
        CONFIG_SCHEMA = _RouteSettings.CONFIG_SCHEMA

    with pytest.raises(RouteSettingsError, match="CONFIG_SCHEMA_VERSION"):
        declaration_of(_app("badfix", auth=BEARER_ONLY, settings=_NoVersion))
    with pytest.raises(RouteSettingsError, match="declaration class"):
        declaration_of(_app("badfix", auth=BEARER_ONLY, settings={"not": "a class"}))


# --- the node ---------------------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-receiver-node-6")
def test_reconcile_writes_one_node_per_switched_mount(routes: list[Any]) -> None:
    from tap_cares.models import Receiver

    assert _reconcile()["created"] == 2
    assert sorted(Receiver.objects.values_list("api_label", flat=True)) == [NO_SETTINGS, WITH_SETTINGS]
    node = Receiver.objects.get(api_label=WITH_SETTINGS)
    assert node.name == WITH_SETTINGS.title()
    assert "/api/routefix/" in node.description
    assert _reconcile() == {"created": 0, "updated": 0, "unchanged": 2, "unswitched": 0}


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-receiver-node-7")
def test_a_label_no_longer_switched_keeps_its_node(
    routes: list[Any], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from tap_cares.models import Receiver

    _reconcile()
    monkeypatch.setattr(mounts_module, "installed_mounts", lambda: [])
    with caplog.at_level(logging.WARNING, logger="tap_cares.receivers.nodes"):
        summary = _reconcile()
    assert summary == {"created": 0, "updated": 0, "unchanged": 0, "unswitched": 2}
    assert Receiver.objects.count() == 2
    assert sum("[6d2f]" in r.getMessage() for r in caplog.records) == 2


# --- the route's settings (req-tap-api-route-switch-5) ----------------------------------------------


@pytest.mark.django_db
@pytest.mark.spec("req-tap-api-route-switch-5")
@pytest.mark.spec("req-tap-cares-receiver-settings-2")
def test_route_settings_reads_the_one_configuration_live(routes: list[Any]) -> None:
    from tap_auth.actors import BOOTLOADER, acting_as, get_builtin_actor
    from tap_cares.receivers.nodes import route_settings
    from tap_cares.services.run_configuration import update_run_configuration

    _reconcile()
    assert route_settings(WITH_SETTINGS) is None  # no configuration yet
    config = _configure(WITH_SETTINGS, {"allowed_origins": ["https://a.example"]})
    assert route_settings(WITH_SETTINGS) == {"allowed_origins": ["https://a.example"]}
    with acting_as(get_builtin_actor(BOOTLOADER)):
        update_run_configuration(config.entity_id, settings={"allowed_origins": []})
    assert route_settings(WITH_SETTINGS) == {"allowed_origins": []}  # the next read, no restart


@pytest.mark.django_db
@pytest.mark.spec("req-tap-api-route-switch-5")
@pytest.mark.spec("req-tap-cares-receiver-settings-2")
def test_route_settings_is_none_for_a_route_with_no_settings(routes: list[Any]) -> None:
    from tap_cares.receivers.nodes import route_settings
    from tap_cares.services.run_configuration import RunConfigurationRefused

    _reconcile()
    assert route_settings(NO_SETTINGS) is None
    with pytest.raises(RunConfigurationRefused, match="declares no settings"):
        _configure(NO_SETTINGS, {})


@pytest.mark.django_db
@pytest.mark.spec("req-tap-api-route-switch-5")
@pytest.mark.spec("req-tap-cares-receiver-settings-2")
def test_route_settings_is_none_with_no_live_node(routes: list[Any]) -> None:
    from tap_cares.receivers.nodes import route_settings

    assert route_settings(WITH_SETTINGS) is None  # reconcile never ran
    assert route_settings("nosuchfix") is None  # not a switched mount at all


@pytest.mark.django_db
@pytest.mark.spec("req-tap-api-route-switch-5")
@pytest.mark.spec("req-tap-cares-receiver-settings-2")
def test_route_settings_is_none_when_the_stored_settings_fail_the_schema(routes: list[Any]) -> None:
    from tap_cares.models import RunConfiguration
    from tap_cares.receivers.nodes import route_settings

    _reconcile()
    config = _configure(WITH_SETTINGS, {"allowed_origins": ["https://a.example"]})
    # Written under the declaration; the stored value then fails it (a row edited outside the write path,
    # or a declaration that tightened), so the route reads nothing rather than something unchecked.
    RunConfiguration.objects.filter(entity_id=config.entity_id).update(  # type: ignore[misc]  # django-stubs: BaseModel manager
        settings={"allowed_origins": "everyone"}
    )
    assert route_settings(WITH_SETTINGS) is None
    # Stamped with a NEWER schema version than the declaration's: nothing migrates backwards, so not read.
    RunConfiguration.objects.filter(entity_id=config.entity_id).update(  # type: ignore[misc]  # django-stubs: BaseModel manager
        settings={"allowed_origins": []}, schema_version=2
    )
    assert route_settings(WITH_SETTINGS) is None


@pytest.mark.django_db
@pytest.mark.spec("req-tap-api-route-switch-5")
@pytest.mark.spec("req-tap-cares-receiver-settings-2")
def test_route_settings_carries_older_settings_forward_by_the_declarations_steps(
    routes: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1807 review: a CONFIG_SCHEMA_VERSION bump must not strand a configuration saved under the old one."""
    from tap_cares.receivers import nodes

    _reconcile()
    _configure(WITH_SETTINGS, {"allowed_origins": ["https://a.example"]})  # stamped version 1

    def _step(settings: dict[str, Any], *, fail: bool = False) -> dict[str, Any]:
        if fail:
            raise ValueError("this step cannot carry it")
        return {**settings, "max_tools": 5}

    def _declared(step: Any) -> Any:
        class _V2:
            CONFIG_SCHEMA = {
                **_RouteSettings.CONFIG_SCHEMA,
                "properties": {
                    **_RouteSettings.CONFIG_SCHEMA["properties"],
                    "max_tools": {"type": "integer"},
                },
                "required": ["allowed_origins", "max_tools"],
            }
            CONFIG_SCHEMA_VERSION = 2
            CONFIG_MIGRATIONS = {2: step}

        return nodes.declaration_of(_app(WITH_SETTINGS, auth=BEARER_ONLY, settings=_V2))

    monkeypatch.setattr(nodes, "route_declaration", lambda label: _declared(_step))
    assert nodes.route_settings(WITH_SETTINGS) == {"allowed_origins": ["https://a.example"], "max_tools": 5}
    # A step that fails carries nothing: the route reads nothing rather than the old shape.
    monkeypatch.setattr(nodes, "route_declaration", lambda label: _declared(lambda s: _step(s, fail=True)))
    assert nodes.route_settings(WITH_SETTINGS) is None


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-receiver-shape-3")
def test_a_routes_configuration_is_refused_as_a_schedule_target(routes: list[Any]) -> None:
    """A receiver is not schedulable: its route's configuration can never be a schedule's target (#1807 review)."""
    from tap.pytest_harness import make_admin_user
    from tap_auth.actors import acting_as
    from tap_cares.services import create_schedule
    from tap_grid.models import Edge

    _reconcile()
    config = _configure(WITH_SETTINGS, {"allowed_origins": []})
    with (
        acting_as(make_admin_user("route-scheduler")),
        pytest.raises(Exception, match="req-tap-cares-receiver-shape-3"),
    ):
        create_schedule(name="never", cron_expression="*/5 * * * *", run_configuration=config)
    targeting = Edge.objects.filter(
        to_entity_id=config.entity_id, edge_type="SCHEDULED_TARGET", entity__deleted_at__isnull=True
    )
    assert not targeting.exists()


@pytest.mark.django_db
@pytest.mark.spec("req-tap-api-route-switch-5")
@pytest.mark.spec("req-tap-cares-receiver-settings-2")
@pytest.mark.parametrize(
    ("who", "ceiling"),
    [
        ("no-read", frozenset({"grid.discover"})),  # a grid.discover-only bearer whose human lacks grid.read
        ("admin", frozenset({"grid.discover"})),  # a human holding grid.read, a token that does not cover it
        ("admin", frozenset()),  # an empty ceiling (SC2): grants nothing
    ],
)
def test_route_settings_are_read_as_core_not_as_the_bearer(
    routes: list[Any], django_user_model: Any, caplog: pytest.LogCaptureFixture, who: str, ceiling: frozenset[str]
) -> None:
    """tap#1762 item 13 (found by mcp-build): a route's settings are core's own configuration, read as the
    receiver actor, so the request's bearer, whatever it holds, still gets its configured route."""
    from tap.pytest_harness import make_admin_user
    from tap_cares.receivers.nodes import route_settings
    from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context

    _reconcile()
    _configure(WITH_SETTINGS, {"allowed_origins": ["https://a.example"]})
    user = make_admin_user(f"route-{who}") if who == "admin" else django_user_model.objects.create_user("route-noread")
    before = get_caller_context()
    set_caller_context(CallerContext(user=user, scope_ceiling=ceiling))
    try:
        with caplog.at_level(logging.WARNING):
            assert route_settings(WITH_SETTINGS) == {"allowed_origins": ["https://a.example"]}
    finally:
        set_caller_context(before)
    assert not [r for r in caplog.records if "[6d2e]" in r.getMessage() or "unguarded" in r.getMessage()]


@pytest.mark.django_db
@pytest.mark.spec("req-tap-api-route-switch-5")
@pytest.mark.spec("req-tap-cares-receiver-settings-2")
def test_route_settings_is_none_for_a_schema_replaced_at_the_same_version(
    routes: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """tap#1762 item 11: settings saved under another schema ($id) at the same version are not served."""
    from tap_cares.receivers import nodes

    _reconcile()
    _configure(WITH_SETTINGS, {"allowed_origins": []})

    class _Replaced:
        CONFIG_SCHEMA = {**_RouteSettings.CONFIG_SCHEMA, "$id": "https://tap.example/tap_cares/tests/other.schema.json"}
        CONFIG_SCHEMA_VERSION = 1

    monkeypatch.setattr(
        nodes,
        "route_declaration",
        lambda label: nodes.declaration_of(_app(label, auth=BEARER_ONLY, settings=_Replaced)),
    )
    assert nodes.route_settings(WITH_SETTINGS) is None


@pytest.mark.django_db
@pytest.mark.spec("req-tap-api-route-switch-5")
@pytest.mark.spec("req-tap-cares-receiver-settings-2")
def test_route_settings_is_none_on_a_read_fault(
    routes: list[Any], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from tap_cares.receivers import nodes

    _reconcile()
    _configure(WITH_SETTINGS, {"allowed_origins": []})

    class _Fault(RuntimeError):
        pass

    def _raise(label: str) -> Any:
        raise _Fault("leak-canary-route-settings")

    monkeypatch.setattr(nodes, "route_declaration", _raise)
    with caplog.at_level(logging.ERROR, logger="tap_cares.receivers.nodes"):
        assert nodes.route_settings(WITH_SETTINGS) is None
    [record] = [r for r in caplog.records if "[6d2e]" in r.getMessage()]
    assert "_Fault" in record.getMessage()
    assert "leak-canary-route-settings" not in record.getMessage()


# --- the version steps ------------------------------------------------------------------------------


def _step(type_slug: str, version: int) -> Any:
    from tap_cares import model_links
    from tap_grid.version_links import Step

    link = model_links.LINKS[type_slug].links[version]
    assert isinstance(link, Step)
    return link


def test_a_stored_receiver_is_refused() -> None:
    from tap_grid.version_links import RecordRefused

    step = _step("receiver", 3)
    assert step.key is None and step.key_refused
    with pytest.raises(RecordRefused, match="names no route"):
        step.upgrade({"name": "n", "receiver_registry": "validation_sample:sample_receiver"})


def test_a_stored_reception_is_refused() -> None:
    from tap_grid.version_links import RecordRefused

    with pytest.raises(RecordRefused, match="credential kind"):
        _step("reception_job", 2).upgrade({"receiver_registry": "a:b", "id": str(uuid.uuid4())})


def test_a_stored_configuration_loses_only_the_activation_fields() -> None:
    step = _step("run_configuration", 5)
    old = {"name": "c", "settings": {}, "desired_state": "active", "receiver_limits": {}, "activated_version": 3}
    assert step.upgrade(old) == {"name": "c", "settings": {}}


# --- the configuration a reception writes under (Q372, Q375) ----------------------------------------


def _configure_around_the_service(label: str, settings: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """A second live configuration of `label`, written with the route-configuration check set aside.

    The service and the grid's own pre-commit check both refuse it (req-tap-api-route-switch-5), so no
    supported write makes one; the reception's refusal (Q375) is the backstop for one that exists anyway.
    """
    from tap_auth.actors import BOOTLOADER, acting_as, get_builtin_actor
    from tap_cares.models import Receiver
    from tap_grid import batch_consistency
    from tap_grid.service_types import WriteOperation
    from tap_grid.services import write_batch

    config_id = uuid.uuid7()
    receiver = Receiver.objects.get(api_label=label)
    payload = {"name": f"{label} second", "configurability": "configurable", "settings": settings}
    checks = {name: check for name, check in batch_consistency._CHECKS.items() if name != "tap_cares.run_configuration"}
    with monkeypatch.context() as patched:
        patched.setattr(batch_consistency, "_CHECKS", checks)
        with acting_as(get_builtin_actor(BOOTLOADER)):
            result = write_batch(
                [
                    WriteOperation(
                        verb="create_node", type_slug="run_configuration", entity_id=config_id, payload=payload
                    ),
                    WriteOperation(
                        verb="create_edge", from_target=config_id, to_target=receiver.entity_id, edge_type="CONFIGURES"
                    ),
                ],
                batch_name="second route configuration",
                batch_description="a second configuration of one route, written around the configuration service",
            )
    assert result.success, result.errors


@pytest.mark.django_db
def test_a_routes_write_configuration_is_its_one_configuration_and_two_are_refused(
    routes: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reception names its route's one live configuration, or none; with two it names neither and is refused.

    Owner rulings Q372 ("caller plus config") and Q375 ("375 refuse"): a reception's write identity carries the
    route's configuration, so a route with more than one live configuration has no one configuration to carry,
    and the write is refused by name rather than recorded as having none.
    """
    from tap_cares.receivers.nodes import RouteConfigurationAmbiguous, route_configuration_id

    _reconcile()
    assert route_configuration_id(WITH_SETTINGS) is None  # no configuration yet
    assert route_configuration_id(NO_SETTINGS) is None
    assert route_configuration_id("no-such-route") is None  # no node

    first = _configure(WITH_SETTINGS, {"allowed_origins": ["https://a.example"]})
    assert route_configuration_id(WITH_SETTINGS) == first.entity_id

    # The configuration service refuses a second configuration of a route (req-tap-api-route-switch-5), so
    # a second one reaches the grid only by a write that goes around it; the reception still refuses it.
    _configure_around_the_service(WITH_SETTINGS, {"allowed_origins": ["https://b.example"]}, monkeypatch)
    with pytest.raises(RouteConfigurationAmbiguous, match="more than one live run configuration") as refused:
        route_configuration_id(WITH_SETTINGS)
    assert refused.value.code == "route_configuration_ambiguous"


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-runconfig-reconcile-8")
@pytest.mark.parametrize(("field", "value"), [("reconcile_authority", False), ("reconcile_budget", 0)])
def test_a_routes_configuration_that_states_a_reconcile_field_is_refused(
    routes: list[Any], field: str, value: Any
) -> None:
    """Only a collector's run reconciles: a receiver's configuration states neither field."""
    from tap_auth.actors import BOOTLOADER, acting_as, get_builtin_actor
    from tap_cares.models import RunConfiguration
    from tap_cares.services.run_configuration import RunConfigurationRefused, create_run_configuration

    _reconcile()
    before = RunConfiguration.all_objects.count()
    with acting_as(get_builtin_actor(BOOTLOADER)), pytest.raises(RunConfigurationRefused) as refused:
        create_run_configuration(
            component=WITH_SETTINGS, name="w", settings={"allowed_origins": []}, **{field: value}
        )
    assert any(f"{field} is not valid on a receiver configuration" in message for _, message in refused.value.errors)
    assert RunConfiguration.all_objects.count() == before


# --- the route configuration's dimension stamp (req-tap-cares-runconfig-stamp-dimensions) -------------


def _stamp_dimension(name: str) -> str:
    from tap_grid.dimension_names import declared
    from tap_grid.service_types import WriteOperation
    from tap_grid.services import write_batch

    result = write_batch(
        [
            WriteOperation(
                verb="create_node",
                type_slug="dimension",
                payload={"name": name, "usable_in_keys": False},
                dimensions={"tap.graph": "web"},
            )
        ]
    )
    assert result.success, result.errors
    return str(declared(name).id)


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-2")
@pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-6")
def test_a_reception_reads_its_routes_stamp_and_records_it(routes: list[Any]) -> None:
    """What a reception gives the write scope and records on its batches, read at the import."""
    from tap_auth.actors import BOOTLOADER, acting_as, get_builtin_actor
    from tap_cares.receivers.reception import _route_stamp
    from tap_cares.services.run_configuration import update_run_configuration

    _reconcile()
    assert _route_stamp(None) == (None, {}, {}), "a route with no configuration stamps and records nothing"
    region = _stamp_dimension("routestamp.region")
    config = _configure(WITH_SETTINGS, {"allowed_origins": ["https://a.example"]})
    recorded, stamp, dropped = _route_stamp(config.entity_id)
    assert recorded is not None and recorded["stamp_dimensions"] == "none"
    assert (stamp, dropped) == ({}, {})

    with acting_as(get_builtin_actor(BOOTLOADER)):
        update_run_configuration(config.entity_id, stamp_dimensions={"routestamp.region": "eu"})
    recorded, stamp, dropped = _route_stamp(config.entity_id)
    assert recorded is not None
    assert recorded["entity_id"] == str(config.entity_id)
    assert recorded["stamp_dimensions"] == {region: "eu"} == stamp
    assert recorded["history_id"] is not None and recorded["version"] >= 2
    assert dropped == {}
