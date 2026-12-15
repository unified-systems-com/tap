"""Password sign-in throttling through django-axes (req-tap-auth-login-throttle).

Every test drives a real login form through the mounted URL with a real client address, never
axes's internals: a throttle is only as good as the path a request actually takes. The failure
limit and cool-off are read from settings rather than restated, so the tests stay true when the
owner changes the proposed numbers (req-tap-auth-login-throttle-8).
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from typing import Any

import pytest
from axes.models import AccessAttempt
from django.conf import settings
from django.contrib.auth import SESSION_KEY, get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.test import Client
from django.utils import timezone

ADMIN_LOGIN = "/admin/login/"
ALLAUTH_LOGIN = "/auth/login/"
USERNAME = "throttle-admin"
# Fixture values for a throwaway test user, named without "password" so the hardcoded-credential
# scanners do not read them as secrets (the house convention, as with `_LEAK_CANARY`).
RIGHT_ENTRY = "correct-horse-battery-staple-41"
WRONG_ENTRY = "wrong-entry-not-it"
ADDRESS = "203.0.113.10"
OTHER_ADDRESS = "198.51.100.20"


@pytest.fixture(autouse=True)
def _password_login_on(settings: Any) -> Iterator[None]:
    """Local password sign-in enabled and allauth's own login limit off.

    allauth limits failed logins at /auth/login/ by itself; left on, it could answer before axes
    and these tests would prove allauth's limit, not this one. The cache holds its counters.
    """
    settings.TAP_LOCAL_PASSWORD_ENABLED = True
    settings.ACCOUNT_RATE_LIMITS = False
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def admin_user(db: None) -> Any:
    return get_user_model().objects.create_superuser(username=USERNAME, email="", password=RIGHT_ENTRY)


class _Clock:
    """A settable ``now`` for axes's cool-off arithmetic and the attempt rows' timestamps."""

    def __init__(self) -> None:
        self.current = timezone.now()

    def __call__(self) -> datetime:
        return self.current

    def advance(self, delta: timedelta) -> None:
        self.current = self.current + delta


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    """Patch every ``now`` the cool-off reads: the attempt time axes stamps on the request, the
    threshold it compares against, and Django's own (the attempt row's ``auto_now_add``)."""
    fake = _Clock()
    monkeypatch.setattr("django.utils.timezone.now", fake)
    monkeypatch.setattr("axes.handlers.proxy.now", fake)
    monkeypatch.setattr("axes.attempts.now", fake)
    return fake


def _client(address: str = ADDRESS, **headers: str) -> Client:
    """A client at ``address`` whose Host passes ALLOWED_HOSTS, sending ``headers`` (META form)."""
    defaults: dict[str, Any] = {"SERVER_NAME": "localhost", "REMOTE_ADDR": address, **headers}
    return Client(**defaults)


def _admin_post(client: Client, username: str, password: str) -> Any:
    return client.post(ADMIN_LOGIN, {"username": username, "password": password, "next": "/admin/"})


def _allauth_post(client: Client, username: str, password: str) -> Any:
    return client.post(ALLAUTH_LOGIN, {"login": username, "password": password})


def _signed_in(client: Client) -> bool:
    return SESSION_KEY in client.session


def _fail_to_limit(client: Client, post: Callable[[Client, str, str], Any], username: str = USERNAME) -> list[int]:
    """Send exactly AXES_FAILURE_LIMIT wrong passwords; return each response's status."""
    return [post(client, username, WRONG_ENTRY).status_code for _ in range(settings.AXES_FAILURE_LIMIT)]


@pytest.mark.django_db
@pytest.mark.spec("req-tap-auth-login-throttle-1")
@pytest.mark.spec("req-tap-auth-login-throttle-2")
def test_admin_login_locks_the_pair_after_the_limit(admin_user: Any) -> None:
    client = _client()
    statuses = _fail_to_limit(client, _admin_post)
    # Below the limit each wrong password is an ordinary failed sign-in; the failure that reaches
    # the limit is already answered as a lockout.
    assert statuses[:-1] == [200] * (settings.AXES_FAILURE_LIMIT - 1)
    assert statuses[-1] == settings.AXES_HTTP_RESPONSE_CODE == 429

    response = _admin_post(client, USERNAME, RIGHT_ENTRY)
    assert response.status_code == 429
    assert not _signed_in(client)


@pytest.mark.django_db
@pytest.mark.spec("req-tap-auth-login-throttle-1")
def test_allauth_login_is_throttled_by_the_same_policy(admin_user: Any) -> None:
    client = _client()
    _fail_to_limit(client, _allauth_post)
    response = _allauth_post(client, USERNAME, RIGHT_ENTRY)
    assert response.status_code == 429
    assert not _signed_in(client)
    assert AccessAttempt.objects.filter(username=USERNAME, ip_address=ADDRESS).exists()


@pytest.mark.django_db
@pytest.mark.spec("req-tap-auth-login-throttle-2")
def test_other_address_is_not_locked_by_these_failures(admin_user: Any) -> None:
    _fail_to_limit(_client(ADDRESS), _admin_post)

    elsewhere = _client(OTHER_ADDRESS)
    response = _admin_post(elsewhere, USERNAME, RIGHT_ENTRY)
    assert response.status_code == 302
    assert _signed_in(elsewhere)


@pytest.mark.django_db
@pytest.mark.spec("req-tap-auth-login-throttle-2")
def test_other_username_from_the_locked_address_is_not_locked(admin_user: Any) -> None:
    get_user_model().objects.create_superuser(username="second-admin", email="", password=RIGHT_ENTRY)
    client = _client()
    _fail_to_limit(client, _admin_post)

    other = _client()
    response = _admin_post(other, "second-admin", RIGHT_ENTRY)
    assert response.status_code == 302
    assert _signed_in(other)


@pytest.mark.django_db
@pytest.mark.spec("req-tap-auth-login-throttle-3")
def test_cool_off_ends_the_lockout(admin_user: Any, clock: _Clock) -> None:
    client = _client()
    _fail_to_limit(client, _admin_post)
    assert _admin_post(client, USERNAME, RIGHT_ENTRY).status_code == 429

    clock.advance(settings.AXES_COOLOFF_TIME + timedelta(seconds=1))
    response = _admin_post(client, USERNAME, RIGHT_ENTRY)
    assert response.status_code == 302
    assert _signed_in(client)


@pytest.mark.django_db
@pytest.mark.spec("req-tap-auth-login-throttle-3")
def test_refused_attempts_during_lockout_do_not_extend_it(admin_user: Any, clock: _Clock) -> None:
    client = _client()
    _fail_to_limit(client, _admin_post)

    # Keep hammering through most of the cool-off: none of it moves the end of the lockout.
    clock.advance(settings.AXES_COOLOFF_TIME - timedelta(seconds=30))
    assert _admin_post(client, USERNAME, WRONG_ENTRY).status_code == 429
    clock.advance(timedelta(seconds=31))

    response = _admin_post(client, USERNAME, RIGHT_ENTRY)
    assert response.status_code == 302
    assert _signed_in(client)


@pytest.mark.django_db
@pytest.mark.spec("req-tap-auth-login-throttle-3")
def test_success_clears_the_count(admin_user: Any) -> None:
    client = _client()
    for _ in range(settings.AXES_FAILURE_LIMIT - 1):
        assert _admin_post(client, USERNAME, WRONG_ENTRY).status_code == 200
    assert _admin_post(client, USERNAME, RIGHT_ENTRY).status_code == 302
    client.logout()

    # Consecutive failures only: after a success the pair has the whole allowance again.
    for _ in range(settings.AXES_FAILURE_LIMIT - 1):
        assert _admin_post(client, USERNAME, WRONG_ENTRY).status_code == 200
    assert _admin_post(client, USERNAME, RIGHT_ENTRY).status_code == 302


@pytest.mark.django_db
@pytest.mark.spec("req-tap-auth-login-throttle-4")
def test_forwarded_for_header_does_not_choose_the_address(admin_user: Any) -> None:
    """A client rotating X-Forwarded-For is still counted against its own peer address."""
    for n in range(settings.AXES_FAILURE_LIMIT):
        client = _client(ADDRESS, HTTP_X_FORWARDED_FOR=f"192.0.2.{n + 1}")
        _admin_post(client, USERNAME, WRONG_ENTRY)

    spoofing = _client(ADDRESS, HTTP_X_FORWARDED_FOR="192.0.2.200")
    assert _admin_post(spoofing, USERNAME, RIGHT_ENTRY).status_code == 429
    assert set(AccessAttempt.objects.values_list("ip_address", flat=True)) == {ADDRESS}


@pytest.mark.django_db
@pytest.mark.spec("req-tap-auth-login-throttle-5")
def test_lockout_answer_is_generic(admin_user: Any) -> None:
    real = _client()
    _fail_to_limit(real, _admin_post, USERNAME)
    real_answer = _admin_post(real, USERNAME, RIGHT_ENTRY)

    ghost = _client(OTHER_ADDRESS)
    _fail_to_limit(ghost, _admin_post, "no-such-user")
    ghost_answer = _admin_post(ghost, "no-such-user", RIGHT_ENTRY)

    assert real_answer.status_code == ghost_answer.status_code == 429
    assert real_answer.content == ghost_answer.content
    assert real_answer.content.decode() == settings.AXES_COOLOFF_MESSAGE
    assert USERNAME.encode() not in real_answer.content
    assert "Access-Control-Allow-Origin" not in real_answer.headers
    # An XHR gets the same answer, not axes's JSON with the username, count and a CORS header.
    xhr = _admin_post(_client(ADDRESS, HTTP_X_REQUESTED_WITH="XMLHttpRequest"), USERNAME, RIGHT_ENTRY)
    assert xhr.status_code == 429
    assert xhr.content == real_answer.content
    assert "Access-Control-Allow-Origin" not in xhr.headers


@pytest.mark.django_db
@pytest.mark.spec("req-tap-auth-login-throttle-5")
def test_allauth_login_under_production_rate_limits(admin_user: Any, settings: Any) -> None:
    """With allauth's own limiter as production has it, a locked /auth/login/ request still gets in nowhere.

    TAP sets no ACCOUNT_RATE_LIMITS, so allauth's default `login_failed` limit (5 per 300 s per login)
    is live there. allauth spends it in `pre_authenticate`, before `authenticate()`; once it is spent
    allauth refuses inside the form and axes never sees the request. So on this path the fixed 429
    answers the failure that sets the lockout, and allauth's form error answers what follows.
    """
    del settings.ACCOUNT_RATE_LIMITS  # back to production: unset, allauth's defaults
    cache.clear()
    client = _client()

    statuses = _fail_to_limit(client, _allauth_post)
    assert statuses[:-1] == [200] * (settings.AXES_FAILURE_LIMIT - 1)
    assert statuses[-1] == 429  # axes's fixed answer to the failure that sets the lockout

    response = _allauth_post(client, USERNAME, RIGHT_ENTRY)
    assert not _signed_in(client)
    assert response.status_code == 200  # allauth's limiter answers first, in the form
    assert "Too many failed login attempts" in response.content.decode()
    assert response.content.decode() != settings.AXES_COOLOFF_MESSAGE
    # And axes still holds the lockout behind it.
    assert AccessAttempt.objects.get(username=USERNAME).failures_since_start == settings.AXES_FAILURE_LIMIT


@pytest.mark.django_db
@pytest.mark.spec("req-tap-auth-login-throttle-6")
def test_failed_attempt_records_username_never_password(admin_user: Any) -> None:
    client = _client()
    _admin_post(client, USERNAME, WRONG_ENTRY)
    _allauth_post(client, USERNAME, WRONG_ENTRY)

    attempts = list(AccessAttempt.objects.filter(username=USERNAME))
    assert attempts, "a failed sign-in must be recorded with the attempted username"
    for attempt in attempts:
        stored = " ".join(str(getattr(attempt, field.attname)) for field in AccessAttempt._meta.concrete_fields)
        assert WRONG_ENTRY not in stored
        assert RIGHT_ENTRY not in stored
        assert attempt.ip_address == ADDRESS


@pytest.mark.django_db
@pytest.mark.spec("req-tap-auth-login-throttle-7")
def test_operator_unlock_command(admin_user: Any) -> None:
    client = _client()
    _fail_to_limit(client, _admin_post)
    assert _admin_post(client, USERNAME, RIGHT_ENTRY).status_code == 429

    call_command("axes_reset_ip_username", ADDRESS, USERNAME)

    response = _admin_post(client, USERNAME, RIGHT_ENTRY)
    assert response.status_code == 302
    assert _signed_in(client)


@pytest.mark.django_db
@pytest.mark.spec("req-tap-auth-login-throttle-6")
def test_no_request_text_is_stored(admin_user: Any) -> None:
    """An extra field's value never reaches the attempt row; axes alone would store the whole form body."""
    canary = "login-throttle-canary-7f3a"
    client = _client()
    client.post(
        ADMIN_LOGIN + f"?extra_query={canary}",
        {"username": USERNAME, "password": WRONG_ENTRY, "next": "/admin/", "extra_field": canary},
    )
    client.post(ALLAUTH_LOGIN, {"login": USERNAME, "password": WRONG_ENTRY, "extra_field": canary})

    attempts = list(AccessAttempt.objects.filter(username=USERNAME))
    assert len(attempts) == 1 and attempts[0].failures_since_start == 2  # both paths, create then update
    stored = " ".join(str(getattr(attempts[0], field.attname)) for field in AccessAttempt._meta.concrete_fields)
    assert canary not in stored
    assert attempts[0].get_data == attempts[0].post_data == ""


@pytest.mark.django_db
@pytest.mark.spec("req-tap-auth-login-throttle-2")
def test_case_variants_of_one_username_share_one_count(admin_user: Any) -> None:
    variants = [USERNAME.upper(), USERNAME.title(), USERNAME]
    # Precondition: every spelling signs in as the same account, which is why they must share a count.
    for spelling in variants:
        probe = _client(OTHER_ADDRESS)
        assert _admin_post(probe, spelling, RIGHT_ENTRY).status_code == 302
        assert probe.session[SESSION_KEY] == str(admin_user.pk)

    client = _client()
    for n in range(settings.AXES_FAILURE_LIMIT):
        _admin_post(client, variants[n % len(variants)], WRONG_ENTRY)

    assert set(AccessAttempt.objects.values_list("username", flat=True)) == {USERNAME}
    for spelling in variants:
        assert _admin_post(_client(), spelling, RIGHT_ENTRY).status_code == 429


@pytest.mark.django_db
@pytest.mark.spec("req-tap-auth-login-throttle-2")
@pytest.mark.parametrize("post", [_admin_post, _allauth_post], ids=["admin", "allauth"])
def test_username_that_lengthens_when_lowered_is_counted(post: Callable[[Client, str, str], Any]) -> None:
    """150 x "İ" passes both forms' 150-character limit but lower-cases to 300 code points, wider
    than the attempt's username column (255). It is counted under a digest key, never cut to fit:
    a cut would merge it with every other long username sharing its first 255 characters."""
    wide = "İ" * 150
    lowered = wide.lower()
    assert len(wide) == 150 and len(lowered) == 300
    width = AccessAttempt._meta.get_field("username").max_length
    assert width is not None and len(lowered) > width

    client = _client()
    statuses = _fail_to_limit(client, post, wide)
    assert statuses[:-1] == [200] * (settings.AXES_FAILURE_LIMIT - 1)  # no 500: each failure is answered
    assert statuses[-1] == 429  # and counted to the lockout

    key = "sha256:" + hashlib.sha256(lowered.encode("utf-8")).hexdigest()
    attempt = AccessAttempt.objects.get(ip_address=ADDRESS)
    assert attempt.username == key
    assert attempt.failures_since_start == settings.AXES_FAILURE_LIMIT
    assert post(client, wide.upper(), WRONG_ENTRY).status_code == 429  # every casing, one count

    # Another long username with the same first 255 lowered characters keeps its own count.
    neighbour = "İ" * 149 + "a"
    assert neighbour.lower()[:width] == lowered[:width]
    assert post(_client(), neighbour, WRONG_ENTRY).status_code == 200


@pytest.mark.django_db
@pytest.mark.spec("req-tap-auth-login-throttle-9")
def test_expired_attempts_are_deleted_at_the_next_sign_in_event(admin_user: Any, clock: _Clock) -> None:
    _admin_post(_client(), USERNAME, WRONG_ENTRY)
    assert AccessAttempt.objects.filter(username=USERNAME).exists()

    clock.advance(settings.AXES_COOLOFF_TIME + timedelta(seconds=1))
    # Any user's sign-in event, from any address, runs the sweep.
    _admin_post(_client(OTHER_ADDRESS), "someone-else", WRONG_ENTRY)

    assert not AccessAttempt.objects.filter(username=USERNAME).exists()
    assert AccessAttempt.objects.filter(username="someone-else").exists()
