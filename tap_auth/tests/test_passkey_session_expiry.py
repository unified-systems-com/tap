"""An anonymous passkey challenge session expires with its challenge (req-tap-auth-passkey-webauthn-16).

``POST /auth/passkey/login/options/`` is the one route where an anonymous browser makes TAP write a
``django_session`` row. Those rows used to live for ``SESSION_COOKIE_AGE`` (two weeks) around a
300-second challenge. These tests pin both halves of the fix: the anonymous, challenge-only session
is given ``CHALLENGE_TTL_SECONDS``, and nothing else is shortened. In particular the session a
sign-in produces (``auth.login`` cycles the key but carries the data, Django's expiry included) gets
back the normal length, whichever way the person signed in.
"""

from __future__ import annotations

import json
from datetime import timedelta
from unittest import mock

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth import login as auth_login
from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.test import Client, RequestFactory
from django.utils import timezone
from webauthn.helpers import base64url_to_bytes

from tap_auth.passkey import challenge

from .test_passkey_assurance import _enroll, _make_authenticator, _mint_admin

User = get_user_model()

OPTIONS = "/auth/passkey/login/options/"
VERIFY = "/auth/passkey/login/verify/"


def _post_options(client: Client):
    return client.post(OPTIONS, data=json.dumps({}), content_type="application/json")


def _row_lifetime(session_key: str | None) -> timedelta:
    """How long the stored row has left, read from the database (what clearsessions reads)."""
    return Session.objects.get(session_key=session_key).expire_date - timezone.now()


@pytest.mark.spec("req-tap-auth-passkey-webauthn-16")
@pytest.mark.django_db
def test_anonymous_options_session_expires_with_the_challenge():
    client = Client()
    assert _post_options(client).status_code == 200

    session = client.session
    assert 0 < session.get_expiry_age() <= challenge.CHALLENGE_TTL_SECONDS
    lifetime = _row_lifetime(session.session_key)
    assert timedelta(0) < lifetime <= timedelta(seconds=challenge.CHALLENGE_TTL_SECONDS)


@pytest.mark.spec("req-tap-auth-passkey-webauthn-16")
@pytest.mark.django_db
def test_repeated_options_keep_the_short_expiry():
    """A second options call (a retried ceremony) on the shortened session stays shortened."""
    client = Client()
    _post_options(client)
    assert _post_options(client).status_code == 200
    assert 0 < client.session.get_expiry_age() <= challenge.CHALLENGE_TTL_SECONDS


@pytest.mark.spec("req-tap-auth-passkey-webauthn-16")
@pytest.mark.django_db
def test_passkey_sign_in_restores_the_normal_session_length():
    invitation, secret = _mint_admin(grants=[])
    authenticator = _make_authenticator(uv=True)
    user = _enroll(authenticator, invitation, secret)

    client = Client()
    options = _post_options(client)
    pre_auth_key = client.session.session_key
    assertion = authenticator.authenticate(
        base64url_to_bytes(options.json()["challenge"]), user_handle=bytes.fromhex(user.webauthn_handle.handle)
    )
    verify = client.post(VERIFY, data=json.dumps({"credential": assertion}), content_type="application/json")
    assert verify.status_code == 200

    session = client.session
    assert session.session_key != pre_auth_key
    assert str(session["_auth_user_id"]) == str(user.pk)
    assert "_session_expiry" not in session
    assert session.get_expiry_age() == settings.SESSION_COOKIE_AGE
    assert _row_lifetime(session.session_key) > timedelta(seconds=challenge.CHALLENGE_TTL_SECONDS * 2)


@pytest.mark.spec("req-tap-auth-passkey-webauthn-16")
@pytest.mark.django_db
def test_authenticated_session_is_never_shortened():
    user = User.objects.create_user(username="signed-in", password=None)
    client = Client()
    client.force_login(user)

    assert _post_options(client).status_code == 200
    session = client.session
    assert "_session_expiry" not in session
    assert session.get_expiry_age() == settings.SESSION_COOKIE_AGE


def _request_with_session(session: SessionStore):
    request = RequestFactory().get("/")
    request.session = session
    request.user = AnonymousUser()
    return request


@pytest.mark.spec("req-tap-auth-passkey-webauthn-16")
@pytest.mark.django_db
def test_anonymous_session_holding_other_state_keeps_its_length():
    """Only a challenge-only session is shortened; another flow's anonymous state is left alone."""
    session = SessionStore()
    session["some_other_flow"] = "state"
    challenge.stash(session, "auth", b"x" * 32)

    assert challenge.bound_anonymous_session(_request_with_session(session), "auth") is False
    assert "_session_expiry" not in session


@pytest.mark.spec("req-tap-auth-passkey-webauthn-16")
@pytest.mark.django_db
def test_any_sign_in_after_options_restores_the_normal_length():
    """A visitor who asked for passkey options and then signed in another way keeps a normal session."""
    session = SessionStore()
    challenge.stash(session, "auth", b"x" * 32)
    request = _request_with_session(session)
    assert challenge.bound_anonymous_session(request, "auth") is True
    assert 0 < session.get_expiry_age() <= challenge.CHALLENGE_TTL_SECONDS

    user = User.objects.create_user(username="other-door", password=None)
    auth_login(request, user, backend="django.contrib.auth.backends.ModelBackend")

    assert "_session_expiry" not in request.session
    assert request.session.get_expiry_age() == settings.SESSION_COOKIE_AGE


@pytest.mark.spec("req-tap-auth-passkey-webauthn-16")
def test_restore_touches_no_expiry_it_did_not_set():
    """An expiry set by something else survives a login: only this module's mark is undone."""
    session = SessionStore()
    session.set_expiry(42)
    assert challenge.restore_session_length(session) is False
    assert session.get_expiry_age() == 42


@pytest.mark.spec("req-tap-auth-passkey-webauthn-16")
@pytest.mark.django_db
def test_an_expiry_another_flow_set_later_survives_sign_in():
    """The marker records the exact value set; a newer expiry from another flow is not cleared."""
    session = SessionStore()
    challenge.stash(session, "auth", b"x" * 32)
    request = _request_with_session(session)
    assert challenge.bound_anonymous_session(request, "auth") is True
    session.set_expiry(60)  # another flow's policy, set after the passkey options

    user = User.objects.create_user(username="short-policy", password=None)
    auth_login(request, user, backend="django.contrib.auth.backends.ModelBackend")

    assert request.session.get_expiry_age() == 60


@pytest.mark.spec("req-tap-auth-passkey-webauthn-16")
@pytest.mark.django_db
def test_a_later_save_does_not_push_the_row_past_the_challenge():
    """The expiry is the challenge's absolute deadline, so a save 200 s later without a new challenge
    leaves the stored row expiring when the challenge does, not 300 s after the save."""
    session = SessionStore()
    challenge.stash(session, "auth", b"x" * 32)
    deadline = session["webauthn_challenge_auth"]["expires_at"]
    assert challenge.bound_anonymous_session(_request_with_session(session), "auth") is True
    session.save()

    later = timezone.now() + timedelta(seconds=200)
    with mock.patch("django.utils.timezone.now", return_value=later):
        session["touched"] = True  # a save that does not re-stash
        session.save()

    expire_date = Session.objects.get(session_key=session.session_key).expire_date
    assert abs(expire_date.timestamp() - deadline) < 1
    assert expire_date < later + timedelta(seconds=challenge.CHALLENGE_TTL_SECONDS - 1)


@pytest.mark.spec("req-tap-auth-passkey-webauthn-16")
@pytest.mark.django_db
def test_anonymous_enrollment_options_row_expires_with_the_challenge():
    """The invite-secret enrollment options also write an anonymous session; it gets the same bound."""
    invitation, secret = _mint_admin()
    client = Client()
    response = client.post(
        f"/auth/enroll/{invitation.public_id}/options/",
        data=json.dumps({"secret": secret}),
        content_type="application/json",
    )
    assert response.status_code == 200

    lifetime = _row_lifetime(client.session.session_key)
    assert timedelta(0) < lifetime <= timedelta(seconds=challenge.CHALLENGE_TTL_SECONDS)
