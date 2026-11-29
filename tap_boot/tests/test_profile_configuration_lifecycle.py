"""One emitter configuration's life through repeated boots: arm, send, reboot, edit, re-arm.

The scenario a demo operator walks (owner ruling 2026-11-28, cares-config Q22b). Each piece has its
own unit test; this pins how they compose across boots, which none of them does:

- an unchanged reboot writes nothing, so an armed configuration stays armed and still sends;
- a hand edit after boot stales the arming, and the next boot puts the profile's version back;
- a changed profile entry writes a new revision, which stales the arming until it is re-armed;
- disabling an entry leaves its configuration where it is, arming included.

Spec: tap_cares/specs/spec-tap-cares-run-configuration.md (req-tap-cares-runconfig-boot-2,
req-tap-cares-runconfig-emitter-arming).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import pytest

from tap_boot.orchestrator import run_boot
from tap_boot.profile import BootProfile, ProfileConfiguration, RequiredSecret
from tap_cares.tests import emitter_kit as kit
from tap_cares.tests.emitter_kit import WIRE, EmitterWorld, emitter_world
from tap_cares.tests.fakes import FAKE_EMITTER_ENVELOPE_KIND

SEND: list[dict[str, Any]] = [{"send": "upload", "answer": "delivered", "status": 200, "ref": "remote-1"}]
OTHER_SEND: list[dict[str, Any]] = [{"send": "upload", "answer": "delivered", "status": 200, "ref": "remote-2"}]


@pytest.fixture
def world() -> Iterator[EmitterWorld]:
    with emitter_world() as w:
        yield w


def _entry(entity_id: str, script: list[dict[str, Any]], *, enabled: bool = True) -> ProfileConfiguration:
    return ProfileConfiguration(
        entity_id=entity_id,
        component_type="emitter",
        component=f"{kit.SCOPE}:scripted",
        name="demo send",
        settings={"script": script},
        enabled=enabled,
        secret=f"{kit.SCOPE}:main",
    )


def _boot(*entries: ProfileConfiguration) -> None:
    run_boot(
        BootProfile(
            profile_id="lifecycle",
            version=1,
            description="test",
            on_failure="abort",
            steps=(),
            required_secrets=(RequiredSecret(kit.SCOPE, "main", FAKE_EMITTER_ENVELOPE_KIND, "the demo send"),),
            configurations=entries,
        )
    )


def _config(entity_id: str) -> Any:
    from tap_cares.models import RunConfiguration

    return RunConfiguration.objects.get(entity_id=uuid.UUID(entity_id))


def _sent(world: EmitterWorld, entity_id: str) -> tuple[bool, str, int]:
    """Run the configuration; return (dry run, why, requests that reached the destination)."""
    before = len(WIRE)
    job = world.run(_config(entity_id))
    return job.dry_run, job.dry_run_reason, len(WIRE) - before


@pytest.mark.django_db(transaction=True)
@pytest.mark.spec("req-tap-cares-runconfig-boot-2")
def test_an_armed_profile_configuration_survives_reboots_until_something_changes_it(world):
    cid = str(uuid.uuid7())

    # First boot: created, unarmed, sends nothing.
    _boot(_entry(cid, SEND))
    assert _sent(world, cid) == (True, "unarmed", 0)

    # Armed, it sends.
    world.arm(_config(cid))
    assert _sent(world, cid) == (False, "", 1)

    # An unchanged reboot writes no revision, so the arming still holds.
    revisions = _config(cid).history.count()
    _boot(_entry(cid, SEND))
    assert _config(cid).history.count() == revisions
    assert _sent(world, cid) == (False, "", 1)

    # A hand edit stales the arming; the next boot puts the profile's settings back,
    # which is another revision, so the arming stays stale.
    world.edit(_config(cid), settings={"script": OTHER_SEND})
    assert _sent(world, cid) == (True, "arm_stale", 0)
    _boot(_entry(cid, SEND))
    assert _config(cid).settings == {"script": SEND}
    assert _sent(world, cid) == (True, "arm_stale", 0)

    # Re-armed, it sends again.
    world.arm(_config(cid))
    assert _sent(world, cid) == (False, "", 1)

    # A changed profile entry is a new revision: stale until re-armed.
    _boot(_entry(cid, OTHER_SEND))
    assert _config(cid).settings == {"script": OTHER_SEND}
    assert _sent(world, cid) == (True, "arm_stale", 0)
    world.arm(_config(cid))
    assert _sent(world, cid) == (False, "", 1)

    # Disabling the entry neither removes the configuration nor touches its arming.
    revisions = _config(cid).history.count()
    _boot(_entry(cid, OTHER_SEND, enabled=False))
    assert _config(cid).history.count() == revisions
    assert _sent(world, cid) == (False, "", 1)
