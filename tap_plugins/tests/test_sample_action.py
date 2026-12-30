"""The sample action in the validation_sample fixture plugin (req-tap-cares-action-sample).

Spec: tap_cares/specs/spec-tap-cares-action.md. The sample is the authoring reference, and these
tests are where "safe to run again" is shown and not asserted: a half run converges, a stale write
conflicts, and two configurations keep apart.

Every test runs the registered sample (`validation_sample:hello`) through `run_action` or the
scheduler, against the plugin's own two node types. The sample reads its persistent node through
Gryphon, on the read-only connection, which sees only committed rows, so the tests are
transactional.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

KEY = "validation_sample:hello"
GREETING_TYPE = "validation_sample__sample_greeting"
STANDING_TYPE = "validation_sample__sample_standing_greeting"
PROFILE = "core_ci"
BOOT_DIR = Path(__file__).resolve().parents[2] / "boot"


def _installed() -> bool:
    from tap_plugins.seeding import PluginNotFound, resolve_tap_plugin

    try:
        resolve_tap_plugin("validation_sample")
    except PluginNotFound:
        return False
    return True


# Installed in the core_ci lane (boot/core_ci.boot.json), like the contract suite's fixtures.
needs_the_plugin = pytest.mark.skipif(not _installed(), reason="validation_sample fixture plugin is not installed")
on_the_grid = pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])


@pytest.fixture
def sample(transactional_db: Any) -> Any:
    """The sample's `Action` node, materialized as boot does it."""
    from tap_auth.actors import BOOTLOADER, acting_as, get_builtin_actor
    from tap_cares.models import Action
    from tap_cares.registry import reconcile_action_nodes

    with acting_as(get_builtin_actor(BOOTLOADER)):
        reconcile_action_nodes()
    return Action.objects.get(action_registry=KEY)


def _configure(greeting: str = "hello") -> Any:
    """An operator's configuration of the sample: it is configurable, so no bundle seeds one."""
    from tap_cares.services import create_run_configuration

    return create_run_configuration(
        component=KEY, name=f"hello {uuid.uuid4().hex[:6]}", settings={"greeting": greeting}
    )


def _run(sample: Any, config: Any) -> Any:
    from tap_cares.services import run_action

    job = run_action(sample, run_configuration=config, manual_run=True, manual_run_source="test")
    job.refresh_from_db()
    return job


def _greetings(job: Any) -> list[Any]:
    from tap_plugin.validation_sample.models import SampleGreeting

    return list(SampleGreeting.objects.filter(tap_run_id=job.entity_id))


def _standing(config: Any) -> Any:
    from tap_plugin.validation_sample.models import SampleStandingGreeting

    return SampleStandingGreeting.objects.get(run_configuration_id=config.entity_id)


def _standing_state() -> list[tuple[str, str, str, int]]:
    """Every standing greeting on the grid: (entity id, configuration, greeting, version)."""
    from tap_plugin.validation_sample.models import SampleStandingGreeting

    rows: list[Any] = list(SampleStandingGreeting.objects.all())
    return sorted((str(row.entity_id), str(row.run_configuration_id), row.greeting, row.entity.version) for row in rows)


def _profile_document(name: str) -> dict[str, Any]:
    document: dict[str, Any] = json.loads((BOOT_DIR / f"{name}.boot.json").read_text(encoding="utf-8"))
    return document


def _apply_the_profiles_configurations() -> Any:
    """Apply the test profile's `configurations` section as boot does; return the sample's configuration."""
    from tap_auth.actors import BOOTLOADER, acting_as, get_builtin_actor
    from tap_boot.orchestrator import _apply_profile_configurations, _configuration_problems, _retained_key_problems
    from tap_boot.profile import load_profile
    from tap_boot.record import NullBootRecord
    from tap_cares.models import RunConfiguration

    profile = load_profile(PROFILE)
    assert _configuration_problems(profile) == [], "the profile's entries pass boot's offline preflight"
    assert _retained_key_problems(profile) == [], "and the check boot makes of the grid before it writes"
    [entry] = [e for e in profile.enabled_configurations if e.component == KEY]
    with acting_as(get_builtin_actor(BOOTLOADER)):
        assert _apply_profile_configurations(profile, lambda *_: None, NullBootRecord()) == []
    return RunConfiguration.objects.get(entity_id=entry.entity_id)


# ---------------------------------------------------------------------------
# The class and its registration
# ---------------------------------------------------------------------------


@needs_the_plugin
@pytest.mark.spec("req-tap-cares-action-sample")
def test_the_sample_declares_every_choice_and_is_registered_configurable() -> None:
    """One setting, no secret, no self-test: each said in the class's own body."""
    from tap_plugin.validation_sample.actions.hello import HelloAction

    from tap_cares.actions import NO_SECRETS, NO_SELF_TEST
    from tap_cares.registry import action_registry

    assert action_registry.get(KEY) is HelloAction
    declared = vars(HelloAction)
    assert declared["SECRETS"] is NO_SECRETS and declared["SELF_TEST"] is NO_SELF_TEST
    assert "RUN_CONFIGURATION" not in declared and "SECRET_KINDS" not in declared and "self_test" not in declared
    assert list(declared["CONFIG_SCHEMA"]["properties"]) == ["greeting"]
    assert declared["CONFIG_SCHEMA"]["additionalProperties"] is False
    assert {"ACTION_VERSION", "DEADLINE", "OVERLAP_WITHIN_CONFIGURATION", "OVERLAP_ACROSS_CONFIGURATIONS"} <= set(
        declared
    )


@needs_the_plugin
@pytest.mark.spec("req-tap-cares-action-sample")
def test_the_two_types_are_a_run_minted_result_and_a_persistent_node_marked_with_its_configuration() -> None:
    from tap_plugin.validation_sample.models import SampleGreeting, SampleStandingGreeting

    from tap_cares.services.run_inspect import _run_minted_types

    assert SampleGreeting.NATURAL_KEY == ("tap_run_id",)
    assert SampleStandingGreeting.NATURAL_KEY == ("run_configuration_id",)
    assert GREETING_TYPE in _run_minted_types() and STANDING_TYPE not in _run_minted_types()
    assert not hasattr(SampleStandingGreeting, "tap_run_id")
    marked: Any = SampleStandingGreeting._meta.get_field("run_configuration_id")
    assert marked.db_index is True


@needs_the_plugin
@pytest.mark.spec("req-tap-cares-runconfig-seed-guard-2")
def test_no_bundle_of_the_plugin_seeds_or_schedules_the_configurable_sample() -> None:
    """A configurable component's configurations are an operator's: the plugin ships none, and no schedule."""
    from tap_cares.seed_guard import read_bundles
    from tap_plugins.seeding import resolve_tap_plugin

    picture = read_bundles([resolve_tap_plugin("validation_sample")])
    named = [endpoint for _config, endpoint, _where in picture.configures]
    assert {"entity_type": "action", "key": {"action_registry": KEY}} not in named
    assert not any("action" in json.dumps(endpoint) for endpoint in named)
    assert picture.schedule_targets == []


# ---------------------------------------------------------------------------
# The test profile
# ---------------------------------------------------------------------------


@needs_the_plugin
@on_the_grid
@pytest.mark.spec("req-tap-cares-action-sample")
def test_the_test_profile_seeds_the_samples_configuration_and_no_schedule(sample: Any) -> None:
    """`core_ci` carries one configuration entry for the sample; applying it twice writes once."""
    from tap_cares.models import Schedule
    from tap_cares.run_configuration_consistency import component_of

    config = _apply_the_profiles_configurations()
    component = component_of(config)
    assert component is not None and component.entity_id == sample.entity_id
    assert (config.configurability, config.seeded_by) == ("configurable", f"boot_profile:{PROFILE}")
    assert list(config.settings) == ["greeting"] and config.secret_ref == ""
    version = config.entity.version
    again = _apply_the_profiles_configurations()
    assert (again.entity_id, again.entity.version) == (config.entity_id, version)
    # The schedule is an operator's (owner ruling 2026-12-04): the profile seeds none, in any step.
    assert not Schedule.objects.exists()
    document = _profile_document(PROFILE)
    assert all(step["type"] == "seed-plugin" for step in document["population"]["steps"])


@pytest.mark.spec("req-tap-cares-action-sample-2")
def test_no_profile_but_a_developers_own_installs_the_fixture_plugin_or_configures_the_sample() -> None:
    """Only `dev_local` profiles carry the sample, and only `core_ci` configures it; no deploy or customer profile does.

    The requirement forbids production profiles, and a profile not marked `dev_local` counts as
    production. `core_dev` installs the fixture plugin too, install-only, so pre-boot reinstalls it
    on every start (tap#1753); it configures nothing.
    """
    carrying = []
    for path in sorted(BOOT_DIR.glob("*.boot.json")):
        document = json.loads(path.read_text(encoding="utf-8"))
        installs = any(p["slug"] == "validation_sample" for p in document.get("install", {}).get("plugins", []))
        configures = any(
            str(e.get("action", "")).startswith("validation_sample:") for e in document.get("configurations", [])
        )
        if installs or configures or "validation_sample" in path.read_text(encoding="utf-8"):
            carrying.append((path.name, document.get("profile_kind"), installs, configures))
    assert all(kind == "dev_local" for _, kind, _, _ in carrying), carrying
    assert [name for name, _, _, configures in carrying if configures] == [f"{PROFILE}.boot.json"]
    assert (f"{PROFILE}.boot.json", "dev_local", True, True) in carrying


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------


def _tick(minutes: int) -> list[Any]:
    from tap_auth.actors import SCHEDULER, acting_as, get_builtin_actor
    from tap_cares.services import evaluate_tick

    at = datetime.now(UTC).replace(second=0, microsecond=0) + timedelta(minutes=minutes)
    with acting_as(get_builtin_actor(SCHEDULER)):
        return list(evaluate_tick(now=at))


@needs_the_plugin
@on_the_grid
@pytest.mark.spec("req-tap-cares-action-sample-1")
def test_a_schedule_an_operator_creates_for_the_profiles_configuration_runs_it_and_the_second_run_names_the_first(
    sample: Any,
) -> None:
    """The done-test: the profile's configuration, a schedule an operator creates with the command, two fires.

    What this does not do is boot a stack: the profile's `configurations` entry is applied by the
    function boot applies it with, on the test database. The boot itself is the cold-boot gate's.
    """
    import io

    from django.contrib.auth import get_user_model
    from django.contrib.auth.models import Group, Permission
    from django.contrib.contenttypes.models import ContentType
    from django.core.management import call_command

    from tap_auth import capabilities
    from tap_auth.actors import SCHEDULER, get_builtin_actor
    from tap_auth.models import Capability
    from tap_cares.models import ActionJob, Schedule, ScheduleFire
    from tap_cares.services.run_inspect import inspect_runs
    from tap_grid.models import Edge

    config = _apply_the_profiles_configurations()
    # The operator's own surface: `manage.py create_schedule`, as a user holding the one capability it needs.
    operator = get_user_model().objects.create_user(username="sample-schedule-operator")
    group = Group.objects.create(name="sample-schedule-operators")
    group.permissions.add(
        Permission.objects.get(
            content_type=ContentType.objects.get_for_model(Capability),
            codename=capabilities.codename_for("cares.manage_schedules"),
        )
    )
    operator.groups.add(group)
    printed = io.StringIO()
    call_command(
        "create_schedule",
        str(config.entity_id),
        "--name",
        "sample, every minute",
        "--cron",
        "* * * * *",
        "--as",
        operator.username,
        stdout=printed,
    )
    [schedule] = list(Schedule.objects.all())
    assert printed.getvalue() == f"schedule {schedule.entity_id}: enabled (* * * * *)\n"

    [fire] = _tick(1)
    first: Any = ActionJob.objects.get()
    assert ScheduleFire.objects.get(entity_id=fire.entity_id).status == "TRIGGERED"
    assert Edge.objects.filter(
        edge_type="TRIGGERED_ACTION", from_entity_id=fire.entity_id, to_entity_id=first.entity_id
    ).exists()
    assert (first.status, first.conclusion) == ("complete", "complete"), first.failure
    assert (first.manual_run, first.requested_by) == (False, get_builtin_actor(SCHEDULER).pk)
    [said] = _greetings(first)
    assert (said.greeting, said.previous_run_id) == (config.settings["greeting"], None)
    # The rows its landed batches wrote (req-tap-cares-run-results-written-6): its greeting, and the
    # standing greeting it created. The second run writes its greeting only.
    assert first.results_written == 2
    assert [s["status"] for s in first.report["scopes"]] == ["complete"]

    _tick(2)
    second: Any = ActionJob.objects.exclude(entity_id=first.entity_id).get()
    assert (second.status, second.conclusion) == ("complete", "complete"), second.failure
    [said_again] = _greetings(second)
    assert said_again.previous_run_id == first.entity_id
    assert said_again.tap_run_id == second.entity_id and len(_greetings(first)) == 1
    assert second.results_written == 1

    # Read back as an operator would: each run minted exactly its one result, stamped with its own id.
    for job in (first, second):
        [run] = inspect_runs(run_id=job.entity_id)
        assert run.minted_by_type == {GREETING_TYPE: 1}
        assert [n["data"]["tap_run_id"] for n in run.minted] == [str(job.entity_id)]
        assert run.run_configuration_version == config.entity.version


@needs_the_plugin
@on_the_grid
@pytest.mark.spec("req-tap-cares-action-sample")
@pytest.mark.spec("req-tap-cares-action-writes-2")
def test_running_twice_over_an_unchanged_grid_leaves_the_persistent_node_as_one_run_would(sample: Any) -> None:
    config = _configure("hello")
    first = _run(sample, config)
    assert (first.status, first.conclusion) == ("complete", "complete"), first.failure
    after_one = _standing_state()
    [(_, marked, greeting, _version)] = after_one
    assert (marked, greeting) == (str(config.entity_id), "hello")
    # Two effects announced, two rows written: the greeting's batch and the standing node's.
    assert (first.effects_recorded, first.results_written) == (2, 2)

    second = _run(sample, config)
    assert (second.status, second.conclusion) == ("complete", "complete"), second.failure
    assert _standing_state() == after_one, "nothing to change, so nothing written: not even a new version"
    assert (second.effects_recorded, second.results_written) == (1, 1)
    assert _greetings(second)[0].previous_run_id == first.entity_id


@needs_the_plugin
@on_the_grid
@pytest.mark.spec("req-tap-cares-action-sample")
@pytest.mark.spec("req-tap-cares-action-writes-5")
def test_a_changed_setting_updates_the_one_persistent_node_at_the_version_read(sample: Any) -> None:
    from tap_cares.services import update_run_configuration

    config = _configure("hello")
    _run(sample, config)
    [(entity_id, _, _, version)] = _standing_state()
    update_run_configuration(config.entity_id, settings={"greeting": "good day"})
    job = _run(sample, config)
    assert (job.status, job.conclusion) == ("complete", "complete"), job.failure
    assert _standing_state() == [(entity_id, str(config.entity_id), "good day", version + 1)]


@needs_the_plugin
@on_the_grid
@pytest.mark.spec("req-tap-cares-action-sample")
def test_a_greeting_longer_than_an_entitys_name_holds_is_kept_whole_and_named_by_its_leading_characters(
    sample: Any,
) -> None:
    """The setting has no upper bound; `Entity.name` does. A valid configuration must not fail at run time."""
    from tap_cares.services import update_run_configuration
    from tap_grid.models import Entity

    limit = Entity._meta.get_field("name").max_length
    assert isinstance(limit, int), "the name column is bounded; the sample's display name is cut to it"
    greeting = "".join(f"{n:04d}," for n in range(limit))  # five times the limit, every stretch distinct
    assert len(greeting) > limit
    config = _configure(greeting)
    job = _run(sample, config)
    assert (job.status, job.conclusion) == ("complete", "complete"), job.failure
    [said] = _greetings(job)
    standing = _standing(config)
    # The whole greeting is in the node's own field; the name is exactly its leading characters.
    assert said.greeting == greeting and standing.greeting == greeting
    assert said.entity.name == greeting[:limit] and standing.entity.name == greeting[:limit]
    assert len(said.entity.name) == limit

    # A change past the cut still reaches the grid: same name, different greeting, one new version.
    version = standing.entity.version
    changed = greeting + "and more"
    assert changed[:limit] == greeting[:limit]
    update_run_configuration(config.entity_id, settings={"greeting": changed})
    again = _run(sample, config)
    assert (again.status, again.conclusion) == ("complete", "complete"), again.failure
    standing = _standing(config)
    assert (standing.greeting, standing.entity.name, standing.entity.version) == (
        changed,
        greeting[:limit],
        version + 1,
    )

    # A short greeting is named by itself, whole.
    short = _run(sample, _configure("hello"))
    assert _greetings(short)[0].entity.name == "hello"


@needs_the_plugin
@on_the_grid
@pytest.mark.spec("req-tap-cares-action-sample-3")
def test_a_run_that_fails_after_its_first_batch_is_repaired_by_the_next(
    sample: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The half run's batch stays visible; the next run leaves the grid as one clean run would."""
    from tap_plugin.validation_sample.actions.hello import HelloAction

    # What one clean run of another configuration with the same greeting leaves: the reference.
    reference = _configure("hello")
    assert _run(sample, reference).status == "complete"
    [(_, _, reference_greeting, reference_version)] = _standing_state()

    config = _configure("hello")
    real_read = HelloAction.read_standing

    def dies(self: Any, configuration_id: str) -> Any:
        raise RuntimeError("died after the first batch")

    monkeypatch.setattr(HelloAction, "read_standing", dies)
    half = _run(sample, config)
    assert (half.status, half.conclusion) == ("failed", "failed")
    assert "died after the first batch" in half.failure
    # Its first batch committed and is still there; the persistent node was never written.
    [said] = _greetings(half)
    assert (said.greeting, half.results_written, half.effects_recorded) == ("hello", 1, 1)
    assert [marked for _, marked, _, _ in _standing_state()] == [str(reference.entity_id)]

    monkeypatch.setattr(HelloAction, "read_standing", real_read)
    repaired = _run(sample, config)
    assert (repaired.status, repaired.conclusion) == ("complete", "complete"), repaired.failure
    # A failed run is no previous run (req-tap-cares-action-series-2): the series starts here.
    assert _greetings(repaired)[0].previous_run_id is None
    mine = _standing(config)
    assert (mine.greeting, mine.entity.version) == (reference_greeting, reference_version)
    assert len(_standing_state()) == 2
    # Apart from run records and run-minted results: the half run's greeting is one of those.
    assert len(_greetings(half)) == 1 and len(_greetings(repaired)) == 1


@needs_the_plugin
@on_the_grid
@pytest.mark.spec("req-tap-cares-action-sample-4")
def test_a_persistent_node_changed_between_the_samples_read_and_its_write_rejects_the_write_whole(
    sample: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tap_plugin.validation_sample.actions.hello import HelloAction

    from tap_cares.services import update_run_configuration
    from tap_grid.caller_context import CallerContext, get_caller_context
    from tap_grid.services import patch_node

    config = _configure("hello")
    assert _run(sample, config).status == "complete"
    [(entity_id, _, _, version)] = _standing_state()
    update_run_configuration(config.entity_id, settings={"greeting": "good day"})

    operator = get_caller_context()  # whoever the test acts as: the other writer
    assert operator is not None
    real_read = HelloAction.read_standing
    read: list[Any] = []

    def read_then_another_writer_changes_it(self: Any, configuration_id: str) -> Any:
        seen = real_read(self, configuration_id)
        # Another writer, in a batch of its own: not the run's actor and not the run's lifecycle batch.
        patched = patch_node(
            entity_id,
            {"greeting": "set by another writer"},
            caller_context=CallerContext(
                user=operator.user,
                batch_name="another writer",
                batch_description="Changes the standing greeting between the sample's read and its write.",
            ),
        )
        assert patched.success, patched.errors
        read.append(seen)
        return seen

    monkeypatch.setattr(HelloAction, "read_standing", read_then_another_writer_changes_it)
    job = _run(sample, config)
    assert [seen["version"] for seen in read] == [version], "the sample decided from the version it read"
    assert (job.status, job.conclusion) == ("failed", "failed")
    assert "entity_version_conflict" in job.failure
    # Nothing of the conditional batch was written: the other writer's value stands, one version on.
    assert _standing_state() == [(entity_id, str(config.entity_id), "set by another writer", version + 1)]
    # The run's first batch had already committed, as any batch does (req-tap-cares-action-writes-4).
    assert len(_greetings(job)) == 1

    monkeypatch.setattr(HelloAction, "read_standing", real_read)
    again = _run(sample, config)
    assert (again.status, again.conclusion) == ("complete", "complete"), again.failure
    assert _standing_state() == [(entity_id, str(config.entity_id), "good day", version + 2)]


@needs_the_plugin
@on_the_grid
@pytest.mark.spec("req-tap-cares-action-sample")
def test_a_standing_node_another_writer_creates_first_is_updated_and_never_doubled(
    sample: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sample's first write is not conditional on the node being absent; this is what happens then.

    GRIFT has no "must not exist" precondition. The node another writer made between the sample's
    read and its import is found by its natural key and updated: one row, the sample's greeting,
    one version on. It is not refused and no second row is made. A limitation the sample states.
    """
    from tap_plugin.validation_sample.actions.hello import HelloAction

    from tap_grid.caller_context import CallerContext, get_caller_context
    from tap_grid.services import create_node

    config = _configure("hello")
    operator = get_caller_context()
    assert operator is not None
    real_read = HelloAction.read_standing
    made: list[str] = []

    def read_then_another_writer_creates_it(self: Any, configuration_id: str) -> Any:
        seen = real_read(self, configuration_id)
        assert seen is None, "the sample read before the other writer wrote"
        created = create_node(
            STANDING_TYPE,
            {"run_configuration_id": configuration_id, "greeting": "set by another writer"},
            caller_context=CallerContext(
                user=operator.user,
                batch_name="another writer",
                batch_description="Creates the standing greeting between the sample's read and its write.",
            ),
        )
        assert created.success, created.errors
        made.append(str(created.entity_id))
        return seen

    monkeypatch.setattr(HelloAction, "read_standing", read_then_another_writer_creates_it)
    job = _run(sample, config)
    assert (job.status, job.conclusion) == ("complete", "complete"), job.failure
    assert _standing_state() == [(made[0], str(config.entity_id), "hello", 2)]


@needs_the_plugin
@on_the_grid
@pytest.mark.spec("req-tap-cares-action-sample-5")
@pytest.mark.spec("req-tap-cares-action-series-1")
def test_two_configurations_keep_their_own_persistent_node_and_their_own_series(sample: Any) -> None:
    from tap_cares.services import update_run_configuration

    one, other = _configure("hello"), _configure("good day")
    first_of_one = _run(sample, one)
    first_of_other = _run(sample, other)
    theirs = _standing(other)
    kept = (str(theirs.entity_id), theirs.greeting, theirs.entity.version)
    assert _standing(one).entity_id != theirs.entity_id

    # A run of one configuration that changes its own node, and one that changes nothing.
    update_run_configuration(one.entity_id, settings={"greeting": "hello again"})
    for _ in range(2):
        job = _run(sample, one)
        assert (job.status, job.conclusion) == ("complete", "complete"), job.failure
    assert _standing(one).greeting == "hello again"
    theirs = _standing(other)
    assert (str(theirs.entity_id), theirs.greeting, theirs.entity.version) == kept
    assert len(_standing_state()) == 2

    # Each configuration is its own series: the other's next run follows its own first run.
    next_of_other = _run(sample, other)
    assert _greetings(next_of_other)[0].previous_run_id == first_of_other.entity_id
    assert _greetings(next_of_other)[0].previous_run_id != first_of_one.entity_id
