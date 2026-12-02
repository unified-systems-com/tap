"""Genesis enrollment + last-admin invariant (req-tap-auth-passkey-genesis).

The ``enroll_admin`` command is the below-the-gate bootstrap: on a fresh instance it
mints the first admin's passkey invitation attributed to ``tap_bootloader`` (attribution,
not authority), and the boot last-admin invariant recognizes that pending invitation as
a path to admin so a freshly-minted-but-unredeemed instance does not fail closed.
"""

from __future__ import annotations

from io import StringIO

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.core.management.base import CommandError

from tap_auth.actors import BOOTLOADER, get_builtin_actor
from tap_auth.boot import _pending_admin_invitation_exists
from tap_auth.invitations import _mint_invitation
from tap_auth.models import Invitation, InvitationAction, InvitationStatus, UserKind


@pytest.mark.spec("req-tap-auth-passkey-genesis-4")
@pytest.mark.django_db
def test_enroll_admin_mints_pending_tap_admin_invitation_attributed_to_bootloader():
    out = StringIO()
    call_command(
        "enroll_admin", "--email", "founder@example.com", "--if-admin-exists", "refuse", "--print-token", stdout=out
    )

    invitation = Invitation.objects.get(email="founder@example.com")
    assert invitation.action == InvitationAction.ENROLL_FIRST
    assert invitation.status == InvitationStatus.PENDING
    assert invitation.grants == ["tap_admin"]
    # issued_by is the bootloader program actor — a truthful audit trail, not authority.
    assert invitation.issued_by_id == get_builtin_actor(BOOTLOADER).pk

    printed = out.getvalue()
    assert f"/auth/enroll/{invitation.public_id}" in printed
    assert "#" in printed  # the one-time secret rides the fragment


@pytest.mark.spec("req-tap-auth-passkey-genesis-4")
@pytest.mark.django_db
def test_enroll_admin_without_print_token_withholds_the_secret():
    out = StringIO()
    call_command("enroll_admin", "--email", "quiet@example.com", "--if-admin-exists", "refuse", stdout=out)
    invitation = Invitation.objects.get(email="quiet@example.com")
    printed = out.getvalue()
    # The public id is shown, but no secret-bearing enrollment link.
    assert invitation.public_id in printed
    assert "#" not in printed


@pytest.mark.spec("req-tap-auth-passkey-genesis-3")
@pytest.mark.django_db
def test_pending_admin_invitation_detected_by_last_admin_invariant_helper():
    assert _pending_admin_invitation_exists() is False
    _mint_invitation(action=InvitationAction.ENROLL_FIRST, email="a@example.com", grants=["tap_admin"])
    assert _pending_admin_invitation_exists() is True


@pytest.mark.spec("req-tap-auth-passkey-genesis-3")
@pytest.mark.django_db
def test_non_admin_pending_invitation_does_not_satisfy_invariant():
    _mint_invitation(action=InvitationAction.ENROLL_FIRST, email="viewer@example.com", grants=["tap_viewer"])
    assert _pending_admin_invitation_exists() is False


def _active_human_admin(username: str = "existing-admin") -> None:
    group, _ = Group.objects.get_or_create(name="tap_admin")
    user = get_user_model().objects.create_user(username=username, user_kind=UserKind.HUMAN)
    user.groups.add(group)


@pytest.mark.spec("req-tap-auth-passkey-genesis-5")
@pytest.mark.django_db
def test_enroll_admin_without_if_admin_exists_is_refused_and_mints_nothing():
    with pytest.raises(CommandError, match="--if-admin-exists is required") as excinfo:
        call_command("enroll_admin", "--email", "undeclared@example.com", stdout=StringIO())
    assert "'refuse'" in str(excinfo.value) and "'add'" in str(excinfo.value), "the error names both choices"
    assert not Invitation.objects.filter(email="undeclared@example.com").exists()


@pytest.mark.spec("req-tap-auth-passkey-genesis-5")
@pytest.mark.django_db
def test_refuse_mints_nothing_once_an_active_human_admin_exists():
    _active_human_admin()
    with pytest.raises(CommandError, match="break-glass") as excinfo:
        call_command(
            "enroll_admin",
            "--email",
            "second@example.com",
            "--if-admin-exists",
            "refuse",
            "--print-token",
            stdout=StringIO(),
        )
    assert "first admin" in str(excinfo.value)
    assert not Invitation.objects.filter(email="second@example.com").exists()


@pytest.mark.spec("req-tap-auth-passkey-genesis-5")
@pytest.mark.django_db
def test_refuse_ignores_an_inactive_or_program_admin():
    group, _ = Group.objects.get_or_create(name="tap_admin")
    gone = get_user_model().objects.create_user(username="gone-admin", user_kind=UserKind.HUMAN, is_active=False)
    gone.groups.add(group)
    program = get_user_model().objects.create_user(username="robot-admin", user_kind=UserKind.PROGRAM)
    program.groups.add(group)
    call_command("enroll_admin", "--email", "first@example.com", "--if-admin-exists", "refuse", stdout=StringIO())
    assert Invitation.objects.filter(email="first@example.com").exists()


@pytest.mark.spec("req-tap-auth-passkey-genesis-5")
@pytest.mark.django_db
def test_add_mints_an_additional_admin_and_says_so():
    _active_human_admin()
    out = StringIO()
    call_command("enroll_admin", "--email", "extra@example.com", "--if-admin-exists", "add", stdout=out)
    assert Invitation.objects.filter(email="extra@example.com", grants=["tap_admin"]).exists()
    assert "additional admin" in out.getvalue()


@pytest.mark.spec("req-tap-auth-passkey-genesis-5")
@pytest.mark.django_db
def test_refuse_mints_nothing_while_a_first_admin_invitation_is_pending():
    # Otherwise an operator could stockpile first-admin links before anyone redeems one.
    call_command("enroll_admin", "--email", "first@example.com", "--if-admin-exists", "refuse", stdout=StringIO())
    with pytest.raises(CommandError, match="already pending"):
        call_command("enroll_admin", "--email", "second@example.com", "--if-admin-exists", "refuse", stdout=StringIO())
    assert not Invitation.objects.filter(email="second@example.com").exists()


@pytest.mark.spec("req-tap-auth-passkey-genesis-5")
@pytest.mark.django_db
def test_refuse_mints_again_once_the_pending_invitation_is_no_longer_live():
    call_command("enroll_admin", "--email", "lost@example.com", "--if-admin-exists", "refuse", stdout=StringIO())
    Invitation.objects.filter(email="lost@example.com").update(status=InvitationStatus.REVOKED)
    call_command("enroll_admin", "--email", "again@example.com", "--if-admin-exists", "refuse", stdout=StringIO())
    assert Invitation.objects.filter(email="again@example.com").exists()
