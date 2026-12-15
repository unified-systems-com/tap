"""Django admin is mounted only when the boot profile turns it on (req-tap-auth-django-admin, Q150).

The test runner states the setting on (``tap/test_settings.py``), so the URLConf the suite loads has
admin. These tests build the project URLConf again from ``tap/urls.py`` with the setting off and on,
point ``ROOT_URLCONF`` at the result, and request it over HTTP.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from django.contrib.auth import authenticate, get_user_model
from django.core.management import call_command
from django.test import Client
from django.urls import NoReverseMatch, clear_url_caches, reverse

from tap import boot_settings
from tap_web import boot as web_boot
from tap_web.boot import django_admin_from_section, django_admin_problem

ENV = "TAP_BOOT_WEB__DJANGO_ADMIN_ENABLED"
REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV, raising=False)


def _project_urlconf(enabled: bool) -> types.ModuleType:
    """``tap/urls.py`` executed afresh into a new module, as the server builds it with the setting ``enabled``.

    The caller sets ``TAP_DJANGO_ADMIN_ENABLED`` first; the module reads it while it executes. The
    module is a new object; ``sys.modules`` keeps the suite's own ``tap.urls``.
    """
    spec = importlib.util.find_spec("tap.urls")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    mounted = {getattr(pattern, "app_name", None) for pattern in module.urlpatterns}
    assert ("admin" in mounted) is enabled
    return module


@pytest.fixture
def admin_off(settings: Any) -> Iterator[None]:
    settings.TAP_DJANGO_ADMIN_ENABLED = False
    settings.ROOT_URLCONF = _project_urlconf(enabled=False)
    clear_url_caches()
    yield
    clear_url_caches()


@pytest.fixture
def admin_on(settings: Any) -> Iterator[None]:
    settings.TAP_DJANGO_ADMIN_ENABLED = True
    settings.ROOT_URLCONF = _project_urlconf(enabled=True)
    clear_url_caches()
    yield
    clear_url_caches()


def _localhost() -> Client:
    # The default `testserver` host fails ALLOWED_HOSTS and every request would be a 400.
    return Client(SERVER_NAME="localhost")


# --- the setting -------------------------------------------------------------------------


@pytest.mark.spec("req-tap-auth-django-admin-1")
def test_off_when_no_layer_sets_it() -> None:
    for section in (None, {}, {"description": "an auth section that says nothing about admin"}):
        resolved = django_admin_from_section(section)
        assert (resolved.enabled, resolved.source, resolved.problem) == (False, "default", None)


@pytest.mark.spec("req-tap-auth-django-admin-1")
def test_the_record_turns_it_on_or_off() -> None:
    assert django_admin_from_section({"django_admin_enabled": True}).enabled is True
    off = django_admin_from_section({"django_admin_enabled": False})
    assert (off.enabled, off.source) == (False, "profile")


@pytest.mark.spec("req-tap-auth-django-admin-2")
def test_the_environment_wins_over_the_record(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV, "off")
    assert django_admin_from_section({"django_admin_enabled": True}).enabled is False
    monkeypatch.setenv(ENV, "true")
    resolved = django_admin_from_section({"django_admin_enabled": False})
    assert (resolved.enabled, resolved.source) == (True, "env")
    monkeypatch.setenv(ENV, "  ")
    assert django_admin_from_section({"django_admin_enabled": True}).source == "profile", "blank is unset"


@pytest.mark.spec("req-tap-auth-django-admin-2")
@pytest.mark.parametrize(
    ("env", "section", "layer"),
    [("ture", {}, "the environment"), (None, {"django_admin_enabled": "yes"}, "the record")],
)
def test_a_value_that_is_not_a_boolean_stays_off_and_boot_refuses_it(
    monkeypatch: pytest.MonkeyPatch, env: str | None, section: dict[str, Any], layer: str
) -> None:
    if env is not None:
        monkeypatch.setenv(ENV, env)
    resolved = django_admin_from_section(section)
    assert resolved.enabled is False
    assert resolved.problem is not None and layer in resolved.problem and ENV in resolved.problem
    problem = django_admin_problem(section, echo=lambda _line: None)
    assert problem is not None and problem.startswith("Django admin: ")


@pytest.mark.spec("req-tap-auth-django-admin-2")
def test_settings_log_a_refused_value_and_keep_admin_off(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(ENV, "maybe")
    with caplog.at_level(logging.WARNING, logger="tap_web.boot"):
        assert web_boot.django_admin_enabled_for_settings("") is False
    assert "Django admin stays off" in caplog.text


@pytest.mark.spec("req-tap-auth-django-admin-2")
def test_the_boot_says_whether_admin_is_mounted_and_records_the_source() -> None:
    lines: list[str] = []
    assert django_admin_problem({"django_admin_enabled": True}, echo=lines.append) is None
    assert django_admin_problem({}, echo=lines.append) is None
    assert lines == ["Django admin: mounted at /admin/ (profile)", "Django admin: not mounted (default)"]
    recorded: list[tuple[str, str, Any, str]] = []
    web_boot.record_django_admin({}, lambda s, k, v, src: recorded.append((s, k, v, src)))
    web_boot.record_django_admin({"django_admin_enabled": True}, lambda s, k, v, src: recorded.append((s, k, v, src)))
    assert recorded == [
        ("web", "django_admin_enabled", False, "default"),
        ("web", "django_admin_enabled", True, "profile"),
    ]


@pytest.mark.spec("req-tap-auth-django-admin-2")
def test_no_flag_is_accepted_because_the_running_server_reads_it() -> None:
    for command in (boot_settings.READ_BY_BOOT, boot_settings.READ_BY_PREBOOT):
        with pytest.raises(boot_settings.BootFlagError, match=ENV):
            boot_settings.parse_set_flags(["web.django_admin_enabled=true"], command=command)


# --- the routes --------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.spec("req-tap-auth-django-admin-3")
@pytest.mark.usefixtures("admin_off")
def test_off_every_admin_path_is_a_404_for_a_signed_in_user() -> None:
    client = _localhost()
    client.force_login(get_user_model().objects.create_superuser(username="root-probe", password="x" * 20))
    for path in ("/admin/", "/admin/login/", "/admin/auth/user/", "/admin/tap_grid/registryproxy/"):
        assert client.get(path).status_code == 404, path
    assert client.post("/admin/login/", {"username": "root-probe", "password": "x" * 20}).status_code == 404


@pytest.mark.django_db
@pytest.mark.spec("req-tap-auth-django-admin-3")
@pytest.mark.usefixtures("admin_off")
def test_off_a_post_to_admin_is_a_404_and_so_is_every_other_method() -> None:
    from tap.urls import ADMIN_OFF_METHODS

    client = _localhost()
    client.force_login(get_user_model().objects.create_superuser(username="root-probe", password="x" * 20))
    assert client.post("/admin/").status_code == 404
    for method in ADMIN_OFF_METHODS:
        response = client.generic(method, "/admin/")
        assert response.status_code == 404, (method, response.status_code)
        assert "Allow" not in response, method


@pytest.mark.django_db
@pytest.mark.spec("req-tap-auth-django-admin-3")
@pytest.mark.usefixtures("admin_off")
def test_off_a_post_without_a_csrf_token_is_refused_as_on_any_other_path() -> None:
    """The CSRF middleware runs before any view, so a token-less POST gets its 403 here as it does on
    ``/auth/logout/``: the same answer, so it tells a caller nothing about ``/admin/``."""
    client = Client(enforce_csrf_checks=True, SERVER_NAME="localhost")
    client.force_login(get_user_model().objects.create_superuser(username="root-probe", password="x" * 20))
    assert client.post("/admin/").status_code == 403
    assert client.post(reverse("account_logout")).status_code == 403


@pytest.mark.django_db
@pytest.mark.spec("req-tap-auth-django-admin-3")
@pytest.mark.usefixtures("admin_off")
def test_off_an_anonymous_caller_is_sent_to_taps_sign_in_and_a_password_signs_nobody_in() -> None:
    get_user_model().objects.create_superuser(username="root-probe", password="x" * 20)
    client = _localhost()
    response = client.get("/admin/login/")
    assert response.status_code == 302
    assert response["Location"].startswith("/auth/passkey/login/"), response["Location"]
    client.post("/admin/login/", {"username": "root-probe", "password": "x" * 20})
    assert "_auth_user_id" not in client.session


@pytest.mark.django_db
@pytest.mark.spec("req-tap-auth-django-admin-3")
@pytest.mark.usefixtures("admin_off")
def test_off_no_admin_url_name_exists_and_taps_own_sign_in_still_renders() -> None:
    with pytest.raises(NoReverseMatch):
        reverse("admin:index")
    with pytest.raises(NoReverseMatch):
        reverse("admin:tap_grid_registryproxy_changelist")
    assert _localhost().get(reverse("passkey_login")).status_code == 200
    assert _localhost().get(reverse("account_login")).status_code == 200


@pytest.mark.django_db
@pytest.mark.spec("req-tap-auth-django-admin-4")
@pytest.mark.usefixtures("admin_on")
def test_on_admin_is_served_with_its_own_login() -> None:
    assert reverse("admin:index") == "/admin/"
    response = _localhost().get("/admin/")
    assert response.status_code == 302
    assert response["Location"].startswith("/admin/login/")
    assert _localhost().get("/admin/login/").status_code == 200


# --- the committed records ---------------------------------------------------------------


@pytest.mark.spec("req-tap-auth-django-admin-5")
def test_only_development_records_turn_admin_on() -> None:
    records = sorted((REPO / "boot").glob("*.boot.json"))
    on = []
    for path in records:
        record = json.loads(path.read_text(encoding="utf-8"))
        if (record.get("web") or {}).get("django_admin_enabled") is True:
            assert record.get("profile_kind") == "dev_local", f"{path.name} turns Django admin on and is not dev_local"
            on.append(path.name)
    assert on == ["core_dev.boot.json", "core_dev_agent.boot.json"]
    for shipped in ("core.boot.json", "core_ci.boot.json", "codespace_demo.boot.json", "operator_sso.boot.json"):
        assert (REPO / "boot" / shipped) in records


@pytest.mark.spec("req-tap-auth-django-admin-5")
def test_the_development_records_load_and_core_dev_still_has_no_auth_section() -> None:
    """The records pass the boot schema, and turning admin on gave core_dev no ``auth`` section.

    An ``auth`` section makes the boot apply the last-admin invariant, which a boot with no users (the
    cold-boot gate boots core_dev that way) cannot satisfy; that is why the setting lives in ``web``.
    """
    from tap_boot.profile import load_profile

    for name in ("core_dev", "core_dev_agent"):
        assert load_profile(name).web == {"django_admin_enabled": True}
    assert "auth" not in json.loads((REPO / "boot" / "core_dev.boot.json").read_text(encoding="utf-8"))


# --- recovery ----------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.spec("req-tap-auth-django-admin-6")
@pytest.mark.usefixtures("admin_off")
def test_recovery_is_manage_py_with_admin_off(monkeypatch: pytest.MonkeyPatch, settings: Any) -> None:
    settings.TAP_LOCAL_PASSWORD_ENABLED = True
    first = "Recovery-probe-1-" + "q" * 12
    monkeypatch.setenv("DJANGO_SUPERUSER_PASSWORD", first)
    call_command("createsuperuser", "--noinput", "--username", "recovery-probe", "--email", "recovery@example.com")
    user = get_user_model().objects.get(username="recovery-probe")
    assert user.is_superuser and user.check_password(first)

    second = "Recovery-probe-2-" + "z" * 12
    monkeypatch.setattr("getpass.getpass", lambda *_args, **_kwargs: second)
    call_command("changepassword", "recovery-probe")
    assert authenticate(username="recovery-probe", password=second) is not None
    assert authenticate(username="recovery-probe", password=first) is None
