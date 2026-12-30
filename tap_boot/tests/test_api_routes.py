"""Routes on from the record: the ``api.routes`` list and what boot does with it (req-boot-api-routes).

Spec: specs/spec-tap-boot-v0.md, "Routes On From The Record"; tap_api/specs/spec-tap-api-v0.md,
``req-tap-api-route-switch``. The mounts here are stand-ins with a preflight the test controls, so
the cases do not depend on which plugins a lane installs. What these tests do not do is serve a
request: that an on switch serves and an off one answers 404 is ``tap_api``'s own suite.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import jsonschema
import pytest

from tap_api.boot import EffectiveRoutes, RouteListError, routes_from_section
from tap_api.models import ApiRoute
from tap_api.mounts import Mount
from tap_boot.orchestrator import BootError, check_profile, run_boot
from tap_boot.profile import BootProfile, BootProfileError, FireCollectorStep, load_profile
from tap_boot.record import BootRecord

ENV = "TAP_BOOT_API__ROUTES"
DIGEST = "d" * 64
_RECORD_SCHEMA = Path(__file__).resolve().parent.parent / "schemas" / "boot-record.schema.json"
_DEV_IDENTITY = {"grid_id": "mint", "secret_key": "mint"}


def _profile(routes: list[str] | None, *steps: Any, on_failure: str = "abort") -> BootProfile:
    return BootProfile(
        profile_id="routes-test",
        version=1,
        description="test",
        on_failure=on_failure,
        steps=tuple(steps),
        api=None if routes is None else {"routes": routes},
        digest=DIGEST,
    )


@pytest.fixture
def mounts(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """Two switched mounts, ``alpha`` and ``beta``, and one session-only; the dict holds each preflight's problems."""
    problems: dict[str, list[str]] = {"alpha": [], "beta": []}

    def mount(label: str, kinds: set[str]) -> Mount:
        config = SimpleNamespace(
            label=label,
            name=label,
            verbose_name=label,
            api_route_preflight=lambda: list(problems.get(label, [])),
            api_route_settings=lambda: None,
        )
        return Mount(label=label, tag=label, router=None, app_config=config, kinds=frozenset(kinds))

    installed = [mount("alpha", {"token"}), mount("beta", {"signed"}), mount("plain", {"session"})]
    monkeypatch.setattr("tap_api.mounts.installed_mounts", lambda: installed)
    monkeypatch.delenv(ENV, raising=False)
    return problems


_BASE: list[Path] = []


@pytest.fixture(autouse=True)
def _record_dir(tmp_path: Path) -> Any:
    """Where :func:`_boot` writes its boot records: a route list is applied only by a boot that has one."""
    _BASE.append(tmp_path)
    yield
    _BASE.clear()


def _boot(profile: BootProfile) -> BootRecord:
    record = BootRecord(profile.profile_id, base_dir=_BASE[0])
    run_boot(profile, record=record)
    return record


def _state() -> dict[str, bool]:
    return {row.app_label: row.serving for row in ApiRoute.objects.all()}


# --- the list and its ladder ------------------------------------------------------------------------


def test_no_layer_gives_no_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV, raising=False)
    assert routes_from_section(None) is None
    assert routes_from_section({}) is None


def test_the_record_list_and_the_environment_over_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV, raising=False)
    assert routes_from_section({"routes": ["alpha"]}) == EffectiveRoutes(("alpha",), "profile")
    assert routes_from_section({"routes": []}) == EffectiveRoutes((), "profile")
    monkeypatch.setenv(ENV, " beta , alpha ")
    assert routes_from_section({"routes": ["alpha"]}) == EffectiveRoutes(("beta", "alpha"), "env")


def test_a_blank_variable_is_absent_and_one_naming_nothing_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV, "   ")
    assert routes_from_section({"routes": ["alpha"]}) == EffectiveRoutes(("alpha",), "profile")
    assert routes_from_section(None) is None
    monkeypatch.setenv(ENV, " , ")
    with pytest.raises(RouteListError, match="names no app label"):
        routes_from_section({"routes": ["alpha"]})


def test_a_repeated_label_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV, "alpha,alpha")
    with pytest.raises(RouteListError, match="more than once"):
        routes_from_section(None)


def test_the_schema_carries_the_section_and_refuses_what_it_does_not_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("tap_boot.profile.boot_dir", lambda: tmp_path)

    def write(name: str, api: Any) -> None:
        doc = {"version": 1, "identity": _DEV_IDENTITY, "install": {"offline": False}, "api": api, "population": {"steps": []}}
        (tmp_path / f"{name}.boot.json").write_text(json.dumps(doc))

    write("good", {"routes": ["mcp"]})
    loaded = load_profile("good")
    assert loaded.api == {"routes": ["mcp"]}
    from tap.boot_records import canonical_digest

    # The digest of what was parsed, equal to the file's canonical digest while the file is unchanged.
    assert loaded.digest == canonical_digest(tmp_path / "good.boot.json")
    for name, api in (
        ("unknown-key", {"routes": [], "on": True}),
        ("no-list", {}),
        ("not-a-label", {"routes": ["Not A Label"]}),
        ("repeated", {"routes": ["mcp", "mcp"]}),
        ("a-string", {"routes": "mcp"}),
    ):
        write(name, api)
        with pytest.raises(BootProfileError, match="schema validation"):
            load_profile(name)


# --- what boot does ---------------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.spec("req-tap-api-route-switch-8")
@pytest.mark.spec("req-boot-api-routes-3")
@pytest.mark.spec("req-boot-record-operator-2")
def test_a_named_route_is_on_after_boot_as_the_records_act(mounts: dict[str, list[str]], tmp_path: Path) -> None:
    record = BootRecord("routes-test", base_dir=tmp_path)
    run_boot(_profile(["alpha"]), record=record)
    assert _state() == {"alpha": True, "beta": False}
    flip = ApiRoute.objects.get(app_label="alpha").history.latest()
    assert flip.record_act == {
        "profile": "routes-test",
        "digest": DIGEST,
        "run_id": record.run_id,
        "source": "profile",
    }
    assert flip.history_user is not None and flip.history_user.tap_builtin_key
    written = json.loads(record.path.read_text())
    jsonschema.validate(written, json.loads(_RECORD_SCHEMA.read_text()))
    assert {"section": "api", "key": "routes", "value": ["alpha"], "source": "profile"} in written["variables"]
    routes = {s["label"]: s for s in written["steps"] if s["type"] == "api-route"}
    assert routes["alpha"]["serving"] is True and routes["alpha"]["status"] == "ok"
    assert routes["beta"]["serving"] is False
    assert "plain" not in routes
    assert [p["status"] for p in written["phases"] if p["phase"] == "api"] == ["ok"]


@pytest.mark.django_db
@pytest.mark.spec("req-boot-api-routes-2")
def test_a_failing_preflight_leaves_the_route_off_and_names_each_problem(
    mounts: dict[str, list[str]], tmp_path: Path
) -> None:
    mounts["alpha"] = ["allowed_origins is unset", "a bound is unset"]
    record = BootRecord("routes-test", base_dir=tmp_path)
    with pytest.raises(BootError, match="allowed_origins is unset") as caught:
        run_boot(_profile(["alpha", "beta"]), record=record)
    assert caught.value.detail == {"refused_routes": {"alpha": ["allowed_origins is unset", "a bound is unset"]}}
    # Every mount was made safe before the step failed: the route that could be vouched for is on.
    assert _state() == {"alpha": False, "beta": True}
    written = json.loads(record.path.read_text())
    step = next(s for s in written["steps"] if s.get("label") == "alpha")
    assert step["status"] == "failed" and step["problems"] == ["allowed_origins is unset", "a bound is unset"]
    assert written["outcome"] == "aborted"


@pytest.mark.django_db
@pytest.mark.spec("req-boot-api-routes-6")
def test_a_route_on_from_an_earlier_boot_is_switched_off_when_its_preflight_fails(
    mounts: dict[str, list[str]],
) -> None:
    _boot(_profile(["alpha"]))
    assert _state()["alpha"] is True
    mounts["alpha"] = ["its configuration was removed"]
    with pytest.raises(BootError, match="switched off"):
        _boot(_profile(["alpha"]))
    row = ApiRoute.objects.get(app_label="alpha")
    assert row.serving is False
    assert row.history.latest().record_act["profile"] == "routes-test"


@pytest.mark.django_db
@pytest.mark.spec("req-boot-api-routes-6")
def test_a_failed_population_still_switches_off_a_route_that_cannot_be_vouched_for(
    mounts: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    _boot(_profile(["alpha"]))
    mounts["alpha"] = ["its configuration was removed"]

    def fail(*args: Any, **kwargs: Any) -> None:
        raise BootError("Population step failed: a collector")

    monkeypatch.setattr("tap_boot.orchestrator._phase_population", fail)
    step = FireCollectorStep(key="any:collector", enabled=True)
    with pytest.raises(BootError, match="Population step failed"):
        _boot(_profile(["alpha"], step, on_failure="continue"))
    assert _state()["alpha"] is False


def _fail_writes_for(monkeypatch: pytest.MonkeyPatch, *failing: str) -> None:
    """Make the switch write raise for the named mounts only; every other mount stores as usual."""
    from tap_api import switch

    real = switch._store

    def store(label: str, serving: bool, **kwargs: Any) -> Any:
        if label in failing:
            raise RuntimeError("the row said leak-canary-text")
        return real(label, serving, **kwargs)

    monkeypatch.setattr(switch, "_store", store)


@pytest.mark.django_db
@pytest.mark.spec("req-boot-api-routes-8")
def test_a_failed_switch_write_does_not_stop_a_later_route_being_taken_away(
    mounts: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _boot(_profile(["beta"]))
    assert _state() == {"alpha": False, "beta": True}
    # alpha is named and its write raises; beta is on from before and this list omits it.
    _fail_writes_for(monkeypatch, "alpha")
    record = BootRecord("routes-test", base_dir=_BASE[0])
    with caplog.at_level("DEBUG"), pytest.raises(BootError, match="could not be written: alpha") as caught:
        run_boot(_profile(["alpha"]), record=record)
    assert _state() == {"alpha": False, "beta": False}
    assert "leak-canary-text" not in caplog.text and "leak-canary-text" not in str(caught.value)
    assert caught.value.detail["unwritten_routes"] == {"alpha": ["its switch write raised RuntimeError"]}
    # The boot record says what happened to each mount, the failed one included.
    written = json.loads(record.path.read_text())
    jsonschema.validate(written, json.loads(_RECORD_SCHEMA.read_text()))
    steps = {s["label"]: s for s in written["steps"] if s.get("type") == "api-route"}
    assert steps["alpha"]["status"] == "failed" and steps["alpha"]["serving"] is False
    assert steps["beta"]["status"] == "ok" and steps["beta"]["serving"] is False and steps["beta"]["changed"] is True


@pytest.mark.django_db
@pytest.mark.spec("req-boot-api-routes-8")
def test_no_route_is_newly_switched_on_while_one_the_list_takes_away_is_still_on(
    mounts: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    _boot(_profile(["beta"]))
    # beta is on and this list omits it, but its write raises; alpha is named and would pass.
    _fail_writes_for(monkeypatch, "beta")
    with pytest.raises(BootError, match="could not be written: beta. No route was newly switched on") as caught:
        _boot(_profile(["alpha"]))
    assert _state() == {"alpha": False, "beta": True}
    assert list(caught.value.detail["unwritten_routes"]) == ["beta"]


@pytest.mark.django_db
@pytest.mark.spec("req-boot-api-routes-8")
def test_a_switch_that_cannot_be_read_after_its_failed_write_is_unknown_and_holds_the_rest(
    mounts: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _boot(_profile(["beta"]))
    # beta is on and this list omits it; its off write raises and so does the read that would say
    # whether it is still on. alpha is named and its preflight passes.
    _fail_writes_for(monkeypatch, "beta")

    def unreadable(label: str) -> bool:
        raise ConnectionError("the reader said leak-canary-text")

    monkeypatch.setattr("tap_api.boot._read_stored", unreadable)
    record = BootRecord("routes-test", base_dir=_BASE[0])
    with caplog.at_level("DEBUG"), pytest.raises(BootError, match="No route was newly switched on") as caught:
        run_boot(_profile(["alpha"]), record=record)
    # A read that failed proves nothing, so alpha was not switched on.
    assert _state() == {"alpha": False, "beta": True}
    assert "leak-canary-text" not in caplog.text and "leak-canary-text" not in str(caught.value)
    assert caught.value.detail["unwritten_routes"]["beta"] == [
        "its switch write raised RuntimeError",
        "its state is unknown: the switch could not be read (ConnectionError)",
    ]
    written = json.loads(record.path.read_text())
    jsonschema.validate(written, json.loads(_RECORD_SCHEMA.read_text()))
    steps = {s["label"]: s for s in written["steps"] if s.get("type") == "api-route"}
    # The record does not say beta is off: the step carries no serving value at all.
    assert steps["beta"]["status"] == "failed" and "serving" not in steps["beta"]
    assert steps["alpha"]["serving"] is False and steps["alpha"]["changed"] is False


@pytest.mark.django_db
@pytest.mark.spec("req-boot-api-routes-6")
def test_a_preflight_that_raises_is_a_refusal_and_the_other_mounts_are_still_switched(
    mounts: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _boot(_profile(["alpha", "beta"]))
    assert _state() == {"alpha": True, "beta": True}

    def boom() -> list[str]:
        raise RuntimeError("the configuration store said leak-canary-text")

    from tap_api import mounts as api_mounts

    alpha = next(m for m in api_mounts.installed_mounts() if m.label == "alpha")
    monkeypatch.setattr(alpha.app_config, "api_route_preflight", boom)
    # alpha is named and its preflight raises; beta is on from before and this list omits it.
    with caplog.at_level("DEBUG"), pytest.raises(BootError, match="its preflight raised RuntimeError") as caught:
        _boot(_profile(["alpha"]))
    # Only the exception's type is logged or reported, never its text.
    assert "leak-canary-text" not in caplog.text and "leak-canary-text" not in str(caught.value)
    assert _state() == {"alpha": False, "beta": False}
    assert list(caught.value.detail["refused_routes"]) == ["alpha"]


@pytest.mark.django_db
@pytest.mark.spec("req-boot-api-routes-6")
def test_a_population_that_fails_with_any_exception_still_reaches_the_api_step(
    mounts: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    _boot(_profile(["alpha"]))
    mounts["alpha"] = ["its configuration was removed"]

    def fail(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("not a BootError")

    monkeypatch.setattr("tap_boot.orchestrator._phase_population", fail)
    step = FireCollectorStep(key="any:collector", enabled=True)
    with pytest.raises(RuntimeError, match="not a BootError"):
        _boot(_profile(["alpha"], step))
    assert _state()["alpha"] is False


@pytest.mark.django_db
@pytest.mark.spec("req-boot-api-routes-6")
def test_a_failed_population_never_newly_switches_a_route_on(
    mounts: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    # beta is on from an earlier boot; alpha has never been on. Both preflights pass.
    _boot(_profile(["beta"]))

    def fail(*args: Any, **kwargs: Any) -> None:
        raise BootError("Population step failed: a collector")

    monkeypatch.setattr("tap_boot.orchestrator._phase_population", fail)
    step = FireCollectorStep(key="any:collector", enabled=True)
    with pytest.raises(BootError, match="Population step failed"):
        _boot(_profile(["alpha", "beta"], step))
    assert _state() == {"alpha": False, "beta": True}
    # And it still takes away: the same failed boot with beta omitted switches it off.
    with pytest.raises(BootError, match="Population step failed"):
        _boot(_profile(["alpha"], step))
    assert _state() == {"alpha": False, "beta": False}


@pytest.mark.django_db
@pytest.mark.spec("req-boot-api-routes-3")
def test_a_route_list_is_refused_before_any_write_without_a_digest_or_a_boot_run(
    mounts: dict[str, list[str]], tmp_path: Path
) -> None:
    with pytest.raises(BootError, match="no boot run id"):
        run_boot(_profile(["alpha"]))
    undigested = BootProfile(
        profile_id="in-code", version=1, description="", on_failure="abort", steps=(), api={"routes": ["alpha"]}
    )
    with pytest.raises(BootError, match="no digest"):
        run_boot(undigested, record=BootRecord("in-code", base_dir=tmp_path))
    assert _state() == {}
    # With no route list, neither is needed.
    run_boot(_profile(None))


@pytest.mark.django_db
@pytest.mark.spec("req-boot-api-routes-4")
def test_an_unknown_or_session_only_label_is_refused_before_any_write(mounts: dict[str, list[str]]) -> None:
    for label in ("gamma", "plain"):
        with pytest.raises(BootError, match=f"names {label}"):
            _boot(_profile(["alpha", label]))
        with pytest.raises(BootError, match=f"names {label}"):
            check_profile(_profile(["alpha", label]))
    assert _state() == {}


@pytest.mark.django_db
@pytest.mark.spec("req-boot-api-routes-5")
@pytest.mark.spec("req-boot-record-operator-1")
def test_no_list_changes_nothing(mounts: dict[str, list[str]], tmp_path: Path) -> None:
    record = BootRecord("routes-test", base_dir=tmp_path)
    run_boot(_profile(None), record=record)
    assert _state() == {}
    ApiRoute.objects.create(app_label="beta", serving=True)
    _boot(_profile(None))
    assert _state() == {"beta": True}
    written = json.loads(record.path.read_text())
    assert not [p for p in written["phases"] if p["phase"] == "api"]
    assert not [v for v in written["variables"] if v["section"] == "api"]


@pytest.mark.django_db
@pytest.mark.spec("req-boot-api-routes-7")
def test_the_environment_alone_switches_a_route_on(
    mounts: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(ENV, "beta")
    record = BootRecord("routes-test", base_dir=tmp_path)
    run_boot(_profile(None), record=record)
    assert _state() == {"alpha": False, "beta": True}
    act = ApiRoute.objects.get(app_label="beta").history.latest().record_act
    assert act["source"] == "env" and act["profile"] == "routes-test" and act["digest"] == DIGEST
    written = json.loads(record.path.read_text())
    assert {"section": "api", "key": "routes", "value": ["beta"], "source": "env"} in written["variables"]


@pytest.mark.django_db
@pytest.mark.spec("req-boot-api-routes-8")
def test_the_list_takes_a_route_away_and_an_empty_list_takes_all(mounts: dict[str, list[str]]) -> None:
    _boot(_profile(["alpha", "beta"]))
    assert _state() == {"alpha": True, "beta": True}
    _boot(_profile(["beta"]))
    assert _state() == {"alpha": False, "beta": True}
    assert ApiRoute.objects.get(app_label="alpha").history.latest().record_act["source"] == "profile"
    # Converged: the same record again flips nothing.
    before = ApiRoute.history.count()
    _boot(_profile(["beta"]))
    assert ApiRoute.history.count() == before
    _boot(_profile([]))
    assert _state() == {"alpha": False, "beta": False}


@pytest.mark.django_db
@pytest.mark.spec("req-tap-api-route-switch")
def test_a_persons_later_flip_is_not_the_records_and_the_next_boot_applies_the_record_again(
    mounts: dict[str, list[str]], django_user_model: Any
) -> None:
    from django.contrib.auth.models import Group
    from django.core.management import call_command

    _boot(_profile(["alpha"]))
    person = django_user_model.objects.create_user(username="route-operator", password="x")
    person.groups.add(Group.objects.get(name="tap_admin"))
    call_command("api_route", "off", "alpha", "--as", person.username)
    row = ApiRoute.objects.get(app_label="alpha")
    assert row.serving is False and row.record_act is None
    assert row.history.latest().history_user == person
    _boot(_profile(["alpha"]))
    row.refresh_from_db()
    assert row.serving is True and row.record_act["profile"] == "routes-test"
