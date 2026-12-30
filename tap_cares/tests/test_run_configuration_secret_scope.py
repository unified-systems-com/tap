"""A configuration names an envelope of its component's own scope, or one the component declares.

Spec: tap_cares/specs/spec-tap-cares-run-configuration.md (req-tap-cares-runconfig-credential-7,
-8, -9; owner ruling 2026-11-29, cares-config Q31, Issue# 1430 - tap).
"""

from __future__ import annotations

import uuid
from typing import Any, ClassVar, cast

import pytest

from tap_cares.collectors import CollectorBase
from tap_cares.models import Collector, RunConfiguration
from tap_cares.registry import reconcile_collector_nodes, register_collector
from tap_cares.run_configuration import ConfigurationDeclarationError, check_declaration
from tap_cares.run_record import RunConfigurationRefusedAtStart, take_snapshot
from tap_cares.services import configuration_state, create_run_configuration, update_run_configuration
from tap_cares.services.run_configuration import RunConfigurationRefused
from tap_cares.tests.fakes import RECONCILE_OFF
from tap_grid.caller_context import CallerContext
from tap_grid.service_types import WriteOperation
from tap_grid.services import write_batch

SCOPE = "tap_cares.tests.secretscope"
SHARED = "tap_cares.tests.shared"
SCHEMA: dict[str, Any] = {
    "$id": "https://example.test/secret-scope/v1",
    "type": "object",
    "additionalProperties": False,
    "properties": {},
}


class OwnScope(CollectorBase):
    CONFIG_SCHEMA: ClassVar[dict[str, Any]] = SCHEMA
    CONFIG_SCHEMA_VERSION: ClassVar[int] = 1
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = True
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = True
    SECRET_KINDS: ClassVar[dict[str, Any]] = {"scope_token": None}

    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        return None


class SharesOne(OwnScope):
    SECRET_SCOPES: ClassVar[tuple[str, ...]] = (SHARED,)


@pytest.fixture
def components(isolate_collector_registry) -> dict[str, Collector]:
    for key, cls in (("own", OwnScope), ("shares", SharesOne)):
        register_collector(key=key, cls=cls, scope=SCOPE, name=f"scope {key}", description="secret scope test")
    reconcile_collector_nodes()
    rows = cast("list[Collector]", list(Collector.objects.filter(collector_registry__startswith=SCOPE)))
    return {c.collector_registry.split(":")[1]: c for c in rows}


def _create(key: str, secret_ref: str) -> RunConfiguration:
    return create_run_configuration(**RECONCILE_OFF, component=f"{SCOPE}:{key}", name="cfg", settings={}, secret_ref=secret_ref)


def _refusal(exc: RunConfigurationRefused) -> str:
    return " | ".join(m for f, m in exc.errors if f == "secret_ref")


class TestDeclaration:
    """req-tap-cares-runconfig-credential-8: the extra scopes are declared, and checked at registration."""

    @pytest.mark.spec("req-tap-cares-runconfig-credential-8")
    def test_declared_scopes_are_read(self):
        assert check_declaration(SharesOne).secret_scopes == frozenset({SHARED})
        assert check_declaration(OwnScope).secret_scopes == frozenset()

    @pytest.mark.spec("req-tap-cares-runconfig-credential-8")
    @pytest.mark.parametrize(
        ("scopes", "fragment"),
        [
            ("shared", "tuple of envelope scopes"),
            (["shared"], "tuple of envelope scopes"),
            (frozenset({"shared"}), "tuple of envelope scopes"),
            ((), "empty"),
            (("a:b",), "one envelope scope"),
            (("",), "one"),
        ],
    )
    def test_a_malformed_declaration_is_refused(self, scopes, fragment):
        bad = type("Bad", (OwnScope,), {"SECRET_SCOPES": scopes})
        with pytest.raises(ConfigurationDeclarationError, match=fragment):
            check_declaration(bad)

    def test_scopes_without_a_secret_kind_are_refused(self):
        bad = type("NoKind", (OwnScope,), {"SECRET_KINDS": {}, "SECRET_SCOPES": (SHARED,)})
        with pytest.raises(ConfigurationDeclarationError, match="no secret kind"):
            check_declaration(bad)


@pytest.mark.django_db
class TestRefusedAtSave:
    """req-tap-cares-runconfig-credential-7."""

    @pytest.mark.spec("req-tap-cares-runconfig-credential-7")
    def test_another_plugins_envelope_is_refused_on_the_field(self, components):
        with pytest.raises(RunConfigurationRefused) as refused:
            _create("own", "other_plugin:token")
        assert "scope 'other_plugin'" in _refusal(refused.value)
        assert not RunConfiguration.objects.filter(secret_ref="other_plugin:token").exists()

    @pytest.mark.spec("req-tap-cares-runconfig-credential-7")
    def test_own_scope_and_a_declared_scope_are_accepted_and_nothing_is_inferred(self, components):
        assert _create("own", f"{SCOPE}:token").secret_ref == f"{SCOPE}:token"
        assert _create("shares", f"{SHARED}:token").secret_ref == f"{SHARED}:token"
        with pytest.raises(RunConfigurationRefused):
            _create("own", f"{SHARED}:token")  # another component's declaration is not this one's

    @pytest.mark.spec("req-tap-cares-runconfig-credential-7")
    def test_an_edit_into_another_scope_is_refused(self, components):
        cfg = _create("own", f"{SCOPE}:token")
        with pytest.raises(RunConfigurationRefused) as refused:
            update_run_configuration(cfg.entity_id, secret_ref="other_plugin:token")
        assert "scope 'other_plugin'" in _refusal(refused.value)
        cfg.refresh_from_db()
        assert cfg.secret_ref == f"{SCOPE}:token"

    @pytest.mark.spec("req-tap-cares-runconfig-credential-7")
    def test_a_batch_write_is_refused_the_same_way(self, components):
        """The GRIFT and seed paths write through write_batch, where the rule lives."""
        config_id = uuid.uuid7()
        result = write_batch(
            [
                WriteOperation(
                    verb="create_node",
                    type_slug="run_configuration",
                    entity_id=config_id,
                    payload={"name": "s", "configurability": "configurable", **RECONCILE_OFF, "settings": {}, "secret_ref": "x:y"},
                ),
                WriteOperation(
                    verb="create_edge",
                    from_target=config_id,
                    to_target=components["own"].entity_id,
                    edge_type="CONFIGURES",
                ),
            ],
            caller_context=CallerContext(),
            batch_name="scope test",
            batch_description="secret scope test write",
        )
        assert not result.success
        fields = {(e.field, e.message) for r in result.results for e in r.errors}
        assert any(f == "secret_ref" and "scope 'x'" in m for f, m in fields)
        assert not RunConfiguration.objects.filter(entity_id=config_id).exists()


@pytest.mark.django_db
class TestStoredOutOfScope:
    """req-tap-cares-runconfig-credential-9: a stored configuration now out of scope is invalid and refuses to run."""

    def _stored(self, components) -> RunConfiguration:
        cfg = _create("own", f"{SCOPE}:token")
        # As a configuration saved before the rule, or one whose component dropped a declared scope, would stand.
        RunConfiguration.objects.filter(entity_id=cfg.entity_id).update(secret_ref="other_plugin:token")  # type: ignore[misc]
        cfg.refresh_from_db()
        return cfg

    @pytest.mark.spec("req-tap-cares-runconfig-credential-9")
    def test_flagged_invalid(self, components):
        state = configuration_state(self._stored(components))
        assert not state.valid
        assert any(f == "secret_ref" and "scope 'other_plugin'" in m for f, m in state.problems)

    @pytest.mark.spec("req-tap-cares-runconfig-credential-9")
    def test_a_run_refuses_before_resolving_the_envelope(self, components, monkeypatch):
        import tap_cares.secrets.registry as secrets

        def never(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("the envelope was resolved")

        monkeypatch.setattr(secrets, "resolve_secret", never)
        cfg = self._stored(components)
        with pytest.raises(RunConfigurationRefusedAtStart, match="scope 'other_plugin'"):
            take_snapshot(cfg.entity_id, components["own"])
