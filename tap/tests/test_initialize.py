"""The initializer: classify the stores, mint once, apply from the stored values, hand on.

Spec: `specs/spec-tap-baked-instance.md` (`req-tap-bake-initializer`, `req-tap-bake-activate`,
`req-tap-bake-installation-identity`). The database side runs against fakes here: a real run
re-keys the owning role, and the stack these tests run in shares that role. The real-database
behaviour (the lock under a race, the re-key, a restart) was proven on a product-image compose
stack and is recorded in tap#1328.
"""

from __future__ import annotations

import os
import shlex
import stat
import subprocess
import sys
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from tap import initialize

URL = "postgres://tap:boot%2Fstrap@db:5432/tap"


@pytest.fixture
def store(tmp_path: Path) -> initialize.StateStore:
    root = tmp_path / "installation"
    root.mkdir(mode=0o700)
    return initialize.StateStore(root)


class _FakeConn:
    def __enter__(self) -> _FakeConn:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


@pytest.fixture
def cluster(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A fake cluster: what the database holds, the passwords tried, and every owner re-key."""
    # Every host that runs the initializer declares how the first admin is produced; tests that are
    # about something else take today's laptop behaviour, and the link tests below override it.
    monkeypatch.setenv("TAP_FIRST_ADMIN_LINK", "print")
    state: dict[str, Any] = {
        "relations": 0, "tap_schema": False, "stamp": "", "rekeys": [], "stamps": [], "tried": [],
        "fail_rekey": False, "locks": 0,
    }  # fmt: skip

    def connect(target: Any, passwords: list[str], dbname: str | None = None, **_: Any) -> _FakeConn:
        state["tried"].append([p for p in passwords if p])
        return _FakeConn()

    @contextmanager
    def lock(conn: Any, dbname: str):
        state["locked"] = dbname
        state["locks"] += 1
        state["held"] = True
        try:
            yield
        finally:
            state["held"] = False

    def rekey(conn: Any, user: str, password: str) -> None:
        if state["fail_rekey"]:
            raise RuntimeError("killed during the re-key")
        state["rekeys"].append((user, password))

    monkeypatch.setattr(initialize, "connect", connect)
    monkeypatch.setattr(initialize, "installation_lock", lock)

    def stamp(conn: Any, dbname: str, activation_id: str, grid_id: str) -> None:
        state["stamp"] = initialize.make_stamp(activation_id, grid_id)
        state["stamps"].append(activation_id)

    monkeypatch.setattr(
        initialize, "database_contents", lambda conn: (state["relations"], state["tap_schema"], state["stamp"])
    )
    monkeypatch.setattr(initialize, "apply_owner_password", rekey)
    monkeypatch.setattr(initialize, "apply_stamp", stamp)
    return state


def _handoff(path: Path) -> dict[str, str]:
    return {k: shlex.split(v)[0] for k, v in (line.split("=", 1) for line in path.read_text().splitlines())}


@pytest.mark.spec("req-tap-bake-initializer-7")
@pytest.mark.parametrize(
    ("identity", "relations", "tap_schema", "stamp", "road"),
    [
        (None, 0, False, "", initialize.ROAD_ACTIVATE),
        (None, 0, False, "a comment someone else wrote", initialize.ROAD_ACTIVATE),
        ({"status": "pending", "activation_id": "A", "progress": {}}, 0, False, "", initialize.ROAD_RESUME),
        ({"status": "active", "activation_id": "A", "progress": {}}, 0, False, "tap-installation:A", initialize.ROAD_FINISH),
        (
            {"status": "active", "activation_id": "A", "progress": {"finish": "done"}},
            50, True, "tap-installation:A", initialize.ROAD_FINISH,
        ),
        # A concurrent start in flight: the cache table exists, migrate has not run yet.
        ({"status": "active", "activation_id": "A", "progress": {}}, 1, False, "tap-installation:A", initialize.ROAD_FINISH),
        ({"status": "pending", "activation_id": "A", "progress": {}}, 0, False, "tap-installation:A", initialize.ROAD_RESUME),
    ],
)  # fmt: skip
def test_each_store_state_has_one_road(identity: Any, relations: int, tap_schema: bool, stamp: str, road: str) -> None:
    assert initialize.classify(identity, relations, tap_schema, stamp) == road


@pytest.mark.spec("req-tap-bake-initializer-7")
@pytest.mark.parametrize(
    ("identity", "relations", "tap_schema", "stamp", "refused"),
    [
        (None, 1, False, "", "no TAP schema"),
        (None, 40, False, "", "no TAP schema"),  # a Django database that is not TAP's
        (None, 50, True, "tap-installation:B", "volume is missing"),
        (None, 1, True, "", "made without the initializer"),  # a lone tap_entity is not adopted
        ({"status": "active", "activation_id": "A", "progress": {"finish": "done"}}, 0, False, "tap-installation:A",
         "stores disagree"),
        ({"status": "active", "activation_id": "A", "progress": {}}, 50, True, "tap-installation:B",
         "different installations"),
        ({"status": "active", "activation_id": "A", "progress": {}}, 50, True, "", "no stamp from this installation"),
        ({"status": "active", "activation_id": "A", "progress": {"finish": "done"}}, 40, False, "tap-installation:A",
         "not TAP's"),
        ({"status": "pending", "activation_id": "A", "progress": {}}, 40, False, "", "no stamp of its own"),
        ({"status": "pending", "activation_id": "A", "progress": {}}, 50, True, "", "no stamp of its own"),
    ],
)  # fmt: skip
def test_unknown_or_mismatched_stores_are_refused(
    identity: Any, relations: int, tap_schema: bool, stamp: str, refused: str
) -> None:
    with pytest.raises(initialize.InitializeError, match=refused):
        initialize.classify(identity, relations, tap_schema, stamp)


@pytest.mark.spec("req-tap-bake-initializer-7")
def test_a_refusal_writes_nothing(store: initialize.StateStore, cluster: dict[str, Any], tmp_path: Path) -> None:
    cluster["relations"] = 1
    handoff = tmp_path / "installation.env"
    with pytest.raises(initialize.InitializeError):
        initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=handoff)
    assert list(store.root.iterdir()) == [] and not handoff.exists() and cluster["rekeys"] == []


@pytest.mark.spec("req-tap-bake-installation-identity-1")
def test_activation_mints_stores_and_hands_on(
    store: initialize.StateStore, cluster: dict[str, Any], tmp_path: Path
) -> None:
    handoff = tmp_path / "installation.env"
    assert initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=handoff) == "activated"
    identity = store.read()
    assert identity is not None and identity["status"] == "active"
    assert cluster["rekeys"] == [("tap", identity["owner_password"])]
    env = _handoff(handoff)
    assert "SECRET_KEY" not in env, "settings reads the key where the record declares it; the hand-off carries none"
    assert env["TAP_GRID_ID"] == identity["grid_id"]
    assert env["TAP_SEARCH_READONLY_PASSWORD"] == identity["search_password"]
    assert env["DATABASE_URL"].startswith("postgres://tap:") and "boot%2Fstrap" not in env["DATABASE_URL"]
    assert stat.S_IMODE(store.identity_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(handoff.stat().st_mode) == 0o600


@pytest.mark.spec("req-tap-bake-installation-identity-2")
def test_two_installations_share_nothing() -> None:
    a, b = initialize.mint_identity(), initialize.mint_identity()
    for key in ("secret_key", "owner_password", "search_password", "grid_id", "activation_id"):
        assert a[key] != b[key], key
    assert len(a["secret_key"]) >= 80


@pytest.mark.spec("req-tap-bake-activate-3")
def test_a_restart_never_mints_again(store: initialize.StateStore, cluster: dict[str, Any], tmp_path: Path) -> None:
    handoff = tmp_path / "installation.env"
    initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=handoff)
    first = store.read()
    assert first is not None
    cluster.update(relations=50, tap_schema=True, rekeys=[], stamps=[])
    minted: list[int] = []

    def must_not_mint() -> dict[str, Any]:
        minted.append(1)
        return initialize.mint_identity()

    assert initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=handoff, minter=must_not_mint) == "finish"
    assert minted == [] and cluster["rekeys"] == [] and cluster["stamps"] == [] and store.read() == first
    assert cluster["tried"][-1][0] == first["owner_password"], (
        "an activated installation connects with its own password"
    )


@pytest.mark.spec("req-tap-bake-activate-5")
def test_an_interrupted_activation_reuses_its_values(
    store: initialize.StateStore, cluster: dict[str, Any], tmp_path: Path
) -> None:
    cluster["fail_rekey"] = True
    with pytest.raises(RuntimeError, match="killed"):
        initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=tmp_path / "a.env")
    pending = store.read()
    assert pending is not None and pending["status"] == "pending", "values are stored before anything is applied"
    cluster["fail_rekey"] = False

    def must_not_mint() -> dict[str, Any]:
        raise AssertionError("a resumed activation mints nothing")

    assert (
        initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=tmp_path / "b.env", minter=must_not_mint) == "activated"
    )
    active = store.read()
    assert active is not None and active["status"] == "active"
    for key in ("secret_key", "owner_password", "grid_id", "activation_id"):
        assert active[key] == pending[key], key
    assert cluster["rekeys"] == [("tap", pending["owner_password"])]


@pytest.mark.spec("req-tap-bake-initializer-7")
def test_a_tap_database_without_an_identity_is_refused_not_adopted(
    store: initialize.StateStore, cluster: dict[str, Any], tmp_path: Path
) -> None:
    cluster.update(relations=50, tap_schema=True)
    handoff = tmp_path / "installation.env"
    with pytest.raises(initialize.InitializeError, match="made without the initializer"):
        initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=handoff)
    assert store.read() is None and not handoff.exists() and cluster["rekeys"] == []


@pytest.mark.spec("req-tap-bake-initializer-2")
def test_a_start_killed_while_issuing_the_link_never_issues_a_second(
    store: initialize.StateStore, cluster: dict[str, Any], tmp_path: Path
) -> None:
    initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=tmp_path / "a.env")
    issued: list[str] = []

    def dies_after_minting(argv: list[str]) -> int:
        if argv[2] == "enroll_admin":
            issued.append("link")
            raise KeyboardInterrupt("killed after the link was printed")
        return 0

    with pytest.raises(KeyboardInterrupt):
        initialize.finish(store, initialize.Target(URL), runner=dies_after_minting)
    identity = store.read()
    assert identity is not None and identity["first_login"] == "issuing"
    initialize.finish(store, initialize.Target(URL), runner=dies_after_minting)
    assert issued == ["link"], "the restart boots but mints no second link"


@pytest.mark.spec("req-tap-bake-installation-identity")
def test_the_installation_volume_must_be_a_durable_mount() -> None:
    text = (Path(__file__).resolve().parents[2] / "docker" / "entrypoint.sh").read_text()
    start = text.index('awk -v p="${TAP_INSTALLATION_DIR}" \'') + len('awk -v p="${TAP_INSTALLATION_DIR}" \'')
    program = text[start : text.index("' /proc/self/mountinfo", start)]
    mountinfo = (
        "36 25 0:41 / /var/lib/tap/installation rw,relatime - ext4 /dev/sda1 rw\n"
        "37 25 0:42 / /var/lib/tap/ram rw,relatime - tmpfs tmpfs rw\n"
    )
    for path, ok in (("/var/lib/tap/installation", True), ("/var/lib/tap/ram", False), ("/absent", False)):
        rc = subprocess.run(  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit — the entrypoint's own awk on fixed input  # nosec B603 B607  # noqa: S603, S607
            ["awk", "-v", f"p={path}", program], input=mountinfo, text=True, capture_output=True
        ).returncode
        assert (rc == 0) is ok, path


def test_the_target_url_is_rebuilt_with_a_quoted_password() -> None:
    target = initialize.Target(URL)
    assert (target.user, target.bootstrap_password, target.dbname) == ("tap", "boot/strap", "tap")
    assert target.with_password("a/b:c@d", "postgres") == "postgres://tap:a%2Fb%3Ac%40d@db:5432/postgres"


def test_the_store_must_be_an_absolute_writable_directory(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for bad in ("", "relative/dir", "/var/../etc", str(tmp_path / "absent")):
        monkeypatch.setenv("TAP_INSTALLATION_DIR", bad)
        with pytest.raises(initialize.InitializeError):
            initialize._store_from_env()
    monkeypatch.setenv("TAP_INSTALLATION_DIR", str(tmp_path))
    assert initialize._store_from_env().root == tmp_path


@pytest.mark.spec("req-tap-bake-initializer")
def test_the_entrypoint_runs_the_initializer_before_any_setting_and_finish_fails_closed() -> None:
    text = (Path(__file__).resolve().parents[2] / "docker" / "entrypoint.sh").read_text()
    init = text.index("python -m tap.initialize run")
    assert init < text.index("python -m tap.preboot")
    # The Codespace derivation reads no setting and runs first: it is the prebuild guard (req-tap-bake-hosts-5).
    assert text.index("/app/scripts/codespace-env") < init
    assert "mounted, durable volume; the installation's identity must outlive the container" in text
    block = text[text.index("==> Installation: Finish") :]
    block = block[: block.index("\nfi\n")]
    assert "if ! /app/.venv/bin/python -m tap.initialize finish; then" in block and "exit 1" in block
    assert "enroll_admin" not in block, "the link is minted under the lock, inside tap.initialize finish"


@pytest.mark.spec("req-tap-bake-initializer")
def test_the_module_imports_without_django() -> None:
    """Settings-free is the security model: the module must load before any setting exists."""
    env = {k: v for k, v in os.environ.items() if k != "DJANGO_SETTINGS_MODULE"}
    probe = (
        "import sys, tap.initialize; print(sorted(m for m in sys.modules if m == 'django' or m.startswith('django.')))"
    )
    # The probe runs this interpreter on a fixed literal; a fresh process is the point of the test.
    out = subprocess.run(  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit — fixed argv, no shell  # nosec B603  # noqa: S603
        [sys.executable, "-c", probe], capture_output=True, text=True, env=env, cwd=Path(__file__).resolve().parents[2]
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "[]"


@pytest.mark.spec("req-tap-bake-initializer-1")
def test_finish_boots_and_issues_the_first_link_once_under_the_lock(
    store: initialize.StateStore, cluster: dict[str, Any], tmp_path: Path
) -> None:
    initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=tmp_path / "a.env")
    calls: list[tuple[str, bool]] = []

    def runner(argv: list[str]) -> int:
        calls.append((argv[2], cluster["held"]))
        return 0

    initialize.finish(store, initialize.Target(URL), runner=runner)
    assert calls == [("boot", True), ("enroll_admin", True)], "boot and the link both run inside the lock"
    identity = store.read()
    assert identity is not None and identity["progress"]["finish"] == "done" and identity["first_login"] == "issued"
    calls.clear()
    initialize.finish(store, initialize.Target(URL), runner=runner)
    assert calls == [("boot", True)], "a second Finish boots again but issues no second link"


@pytest.mark.spec("req-tap-bake-initializer")
def test_a_failed_boot_is_fatal_and_records_no_finish(
    store: initialize.StateStore, cluster: dict[str, Any], tmp_path: Path
) -> None:
    initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=tmp_path / "a.env")
    with pytest.raises(initialize.InitializeError, match="boot failed"):
        initialize.finish(store, initialize.Target(URL), runner=lambda argv: 1)
    identity = store.read()
    assert identity is not None and "finish" not in identity["progress"] and identity["first_login"] == "pending"


@pytest.mark.spec("req-tap-bake-initializer-1")
def test_schema_steps_run_under_the_lock(store: initialize.StateStore, cluster: dict[str, Any], tmp_path: Path) -> None:
    initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=tmp_path / "a.env")
    seen: list[bool] = []

    def runner(argv: list[str]) -> int:
        seen.append(cluster["held"])
        return 3

    assert (
        initialize.locked(store, initialize.Target(URL), ["uv", "run", "python", "manage.py", "migrate"], runner=runner)
        == 3
    )
    assert seen == [True], "the step ran inside the lock and its exit status is passed back"
    text = (Path(__file__).resolve().parents[2] / "docker" / "entrypoint.sh").read_text()
    for step in ("manage.py createcachetable", 'manage.py "$MIGRATE_COMMAND"'):
        line = next(ln for ln in text.splitlines() if step in ln and not ln.lstrip().startswith(("#", "echo")))
        assert line.startswith('"${TAP_LOCKED[@]}" uv run python'), line


@pytest.mark.spec("req-tap-bake-initializer-2")
def test_a_failed_link_mint_is_never_retried_automatically(
    store: initialize.StateStore, cluster: dict[str, Any], tmp_path: Path
) -> None:
    initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=tmp_path / "a.env")
    minted: list[int] = []

    def enroll_fails(argv: list[str]) -> int:
        if argv[2] == "enroll_admin":
            minted.append(1)
            return 1
        return 0

    initialize.finish(store, initialize.Target(URL), runner=enroll_fails)
    initialize.finish(store, initialize.Target(URL), runner=enroll_fails)
    identity = store.read()
    assert identity is not None and identity["first_login"] == "issuing"
    assert minted == [1], "a failed enroll_admin may have printed a link, so it is not run again"


@pytest.mark.spec("req-tap-bake-hosts-5")
def test_a_named_owner_is_the_first_admin_and_no_link_is_issued(
    store: initialize.StateStore, cluster: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TAP_FIRST_ADMIN_LINK", "owner")
    monkeypatch.setenv("TAP_AUTH_INSTANCE_OWNER", '{"login": "visitor", "user_id": "42"}')
    initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=tmp_path / "a.env")
    calls: list[str] = []

    def runner(argv: list[str]) -> int:
        calls.append(argv[2])
        return 0

    initialize.finish(store, initialize.Target(URL), runner=runner)
    initialize.finish(store, initialize.Target(URL), runner=runner)
    assert calls == ["boot", "boot"], "boot runs each time; enroll_admin never"
    identity = store.read()
    assert identity is not None and identity["first_login"] == "owner"


@pytest.mark.spec("req-tap-bake-hosts-5")
def test_a_codespace_on_the_initializers_road_is_guarded_keyed_and_booted_once() -> None:
    text = (Path(__file__).resolve().parents[2] / "docker" / "entrypoint.sh").read_text()
    derive = text[
        text.index("# Codespaces derivation (gs#101)") : text.index("# Initializer (req-tap-bake-initializer")
    ]
    # A prebuild has no name: the derivation aborts, and exits, before the initializer can mint anything.
    assert "emit_abort codespace-derive" in derive and "exit 1" in derive
    # The first pass derives no key: only the record the derivation names says where the key comes from.
    assert "/app/scripts/codespace-env --output \"$_cs_env\" --force --no-secret-key" in derive
    key_pass = text[text.index("# A Codespace whose record takes its secret key from the environment") :]
    assert key_pass.index('"${TAP_IDENTITY_SECRET_KEY}" == "environment"') < key_pass.index("tap.initialize run")
    # Finish boots an initialized installation; the Codespace's own boot stands aside.
    assert 'if [ "${CODESPACES:-}" = "true" ] && [ -z "${TAP_INITIALIZED}" ]; then' in text


@pytest.mark.spec("req-tap-bake-hosts-5", "req-tap-bake-initializer-10")
@pytest.mark.parametrize(
    "owner", ["", " ", "{}", "null", "[]", "not json", '{"login": "visitor"}', '{"user_id": "abc"}']
)
def test_an_owner_that_names_nobody_is_refused_not_replaced_by_a_link(
    owner: str, store: initialize.StateStore, cluster: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TAP_FIRST_ADMIN_LINK", "owner")
    monkeypatch.setenv("TAP_AUTH_INSTANCE_OWNER", owner)
    initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=tmp_path / "a.env")
    calls: list[str] = []

    def runner(argv: list[str]) -> int:
        calls.append(argv[2])
        return 0

    with pytest.raises(initialize.InitializeError, match="names nobody"):
        initialize.finish(store, initialize.Target(URL), runner=runner)
    assert "enroll_admin" not in calls, "no link is issued in the owner's place"


@pytest.mark.spec("req-tap-bake-initializer-10")
def test_print_issues_the_link_even_when_an_owner_is_named(
    store: initialize.StateStore, cluster: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Nothing is inferred from the owner variable any more: print means print.
    monkeypatch.setenv("TAP_AUTH_INSTANCE_OWNER", '{"login": "visitor", "user_id": "42"}')
    initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=tmp_path / "a.env")
    calls: list[str] = []

    def runner(argv: list[str]) -> int:
        calls.append(argv[2])
        return 0

    initialize.finish(store, initialize.Target(URL), runner=runner)
    assert calls == ["boot", "enroll_admin"]
    identity = store.read()
    assert identity is not None and identity["first_login"] == "issued"


@pytest.mark.spec("req-tap-bake-initializer-10")
def test_none_issues_no_link(
    store: initialize.StateStore, cluster: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TAP_FIRST_ADMIN_LINK", "none")
    initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=tmp_path / "a.env")
    calls: list[str] = []

    def runner(argv: list[str]) -> int:
        calls.append(argv[2])
        return 0

    initialize.finish(store, initialize.Target(URL), runner=runner)
    initialize.finish(store, initialize.Target(URL), runner=runner)
    assert calls == ["boot", "boot"], "boot runs each time; enroll_admin never"
    identity = store.read()
    assert identity is not None and identity["first_login"] == "none"


@pytest.mark.spec("req-tap-bake-initializer-10")
@pytest.mark.parametrize("value", [None, "", "yes", "Print"])
def test_an_undeclared_link_mode_is_refused_before_boot(
    value: str | None,
    store: initialize.StateStore,
    cluster: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=tmp_path / "a.env")
    if value is None:
        monkeypatch.delenv("TAP_FIRST_ADMIN_LINK", raising=False)
    else:
        monkeypatch.setenv("TAP_FIRST_ADMIN_LINK", value)
    calls: list[str] = []

    def runner(argv: list[str]) -> int:
        calls.append(argv[2])
        return 0

    with pytest.raises(initialize.InitializeError, match="print, owner, none"):
        initialize.finish(store, initialize.Target(URL), runner=runner)
    assert calls == [], "refused before boot runs"


@pytest.mark.spec("req-tap-auth-passkey-genesis-5")
def test_the_initializer_mints_the_first_admin_link_with_refuse(
    store: initialize.StateStore, cluster: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The automatic first-activation mint is first-admin-only: it declares refuse, never add.
    monkeypatch.delenv("TAP_AUTH_INSTANCE_OWNER", raising=False)
    initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=tmp_path / "a.env")
    minted: list[list[str]] = []

    def runner(argv: list[str]) -> int:
        if argv[2] == "enroll_admin":
            minted.append(argv)
        return 0

    initialize.finish(store, initialize.Target(URL), runner=runner)
    assert len(minted) == 1
    argv = minted[0]
    assert argv[argv.index("--if-admin-exists") + 1] == "refuse"


@pytest.mark.spec("req-tap-bake-initializer-10")
def test_an_undeclared_link_mode_stops_run_before_anything_is_minted(
    store: initialize.StateStore, cluster: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("TAP_FIRST_ADMIN_LINK", raising=False)
    with pytest.raises(initialize.InitializeError, match="TAP_FIRST_ADMIN_LINK"):
        initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=tmp_path / "a.env")
    assert store.read() is None, "no identity minted"


def _recorder(calls: list[str]) -> Callable[[list[str]], int]:
    """A runner that records each manage.py subcommand and succeeds."""

    def runner(argv: list[str]) -> int:
        calls.append(argv[2])
        return 0

    return runner


def _settle_under(
    mode: str, store: initialize.StateStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> list[str]:
    """Activate and finish once under `mode` with a named owner; return the runner's call log."""
    monkeypatch.setenv("TAP_FIRST_ADMIN_LINK", mode)
    monkeypatch.setenv("TAP_AUTH_INSTANCE_OWNER", '{"login": "visitor", "user_id": "42"}')
    initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=tmp_path / "a.env")
    calls: list[str] = []
    initialize.finish(store, initialize.Target(URL), runner=_recorder(calls))
    return calls


@pytest.mark.spec("req-tap-bake-initializer-10")
@pytest.mark.parametrize("settled", ["owner", "none"])
def test_switching_to_print_after_the_first_admin_is_settled_issues_no_link(
    settled: str, store: initialize.StateStore, cluster: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _settle_under(settled, store, tmp_path, monkeypatch)
    monkeypatch.setenv("TAP_FIRST_ADMIN_LINK", "print")
    initialize.finish(store, initialize.Target(URL), runner=_recorder(calls))
    assert calls == ["boot", "boot"], "a later print declaration never mints on restart"
    identity = store.read()
    assert identity is not None and identity["first_login"] == settled


@pytest.mark.spec("req-tap-bake-initializer-10")
def test_owner_is_revalidated_on_every_start(
    store: initialize.StateStore, cluster: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settle_under("owner", store, tmp_path, monkeypatch)
    monkeypatch.setenv("TAP_AUTH_INSTANCE_OWNER", "")
    with pytest.raises(initialize.InitializeError, match="names nobody"):
        initialize.finish(store, initialize.Target(URL), runner=lambda argv: 0)


# =============================================================================
# The declared grid id (req-tap-bake-identity-declared, tap#1731)
# =============================================================================

NAMED = "019af0c2-6b1e-7c3d-9e4f-0a1b2c3d4e5f"
OTHER = "019af0c2-6b1e-7c3d-9e4f-ffffffffffff"


@pytest.mark.spec("req-tap-bake-identity-declared-3")
def test_an_empty_installation_adopts_a_named_grid_id(
    store: initialize.StateStore, cluster: dict[str, Any], tmp_path: Path
) -> None:
    handoff = tmp_path / "installation.env"
    assert initialize.run(store, initialize.Target(URL), declared_grid_id=NAMED, mint_secret_key=True, handoff=handoff) == "activated"
    identity = store.read()
    assert identity is not None and identity["grid_id"] == NAMED
    assert initialize.parse_stamp(cluster["stamp"])[1] == NAMED, "the database carries the grid id in its stamp"
    assert _handoff(handoff)["TAP_GRID_ID"] == NAMED
    # The other values are still minted per installation: a named grid id shares nothing else.
    assert identity["owner_password"] and identity["secret_key"] and cluster["rekeys"] == [("tap", identity["owner_password"])]


@pytest.mark.spec("req-tap-bake-identity-declared-3")
def test_a_restart_with_the_same_named_grid_id_takes_finish(
    store: initialize.StateStore, cluster: dict[str, Any], tmp_path: Path
) -> None:
    initialize.run(store, initialize.Target(URL), declared_grid_id=NAMED, mint_secret_key=True, handoff=tmp_path / "a.env")
    cluster.update(relations=50, tap_schema=True)
    assert initialize.run(store, initialize.Target(URL), declared_grid_id=NAMED, mint_secret_key=True, handoff=tmp_path / "b.env") == "finish"


@pytest.mark.spec("req-tap-bake-identity-declared-3")
def test_mint_keeps_the_grid_id_it_minted(store: initialize.StateStore, cluster: dict[str, Any], tmp_path: Path) -> None:
    initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=tmp_path / "a.env")
    first = store.read()
    assert first is not None and initialize.parse_stamp(cluster["stamp"])[1] == first["grid_id"]
    cluster.update(relations=50, tap_schema=True)
    initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=tmp_path / "b.env")
    assert _handoff(tmp_path / "b.env")["TAP_GRID_ID"] == first["grid_id"]


@pytest.mark.spec("req-tap-bake-identity-declared-3")
def test_a_different_named_grid_id_is_refused_naming_both(
    store: initialize.StateStore, cluster: dict[str, Any], tmp_path: Path
) -> None:
    initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=tmp_path / "a.env")
    kept = store.read()
    assert kept is not None
    cluster.update(relations=50, tap_schema=True, rekeys=[], stamps=[])
    handoff = tmp_path / "b.env"
    with pytest.raises(initialize.InitializeError) as refused:
        initialize.run(store, initialize.Target(URL), declared_grid_id=OTHER, mint_secret_key=True, handoff=handoff)
    assert OTHER in str(refused.value) and kept["grid_id"] in str(refused.value)
    assert store.read() == kept and not handoff.exists() and cluster["rekeys"] == [] and cluster["stamps"] == []


@pytest.mark.spec("req-tap-bake-identity-declared-3")
@pytest.mark.parametrize(
    ("declared", "kept", "stamped", "refused"),
    [
        (NAMED, OTHER, "", "installation volume carries grid id"),
        (NAMED, None, OTHER, "database carries grid id"),
        (NAMED, NAMED, OTHER, "database carries grid id"),
        (None, NAMED, OTHER, "different grids"),
    ],
)  # fmt: skip
def test_the_volume_and_the_database_must_both_carry_the_declared_id(
    declared: str | None, kept: str | None, stamped: str, refused: str
) -> None:
    identity = {"grid_id": kept, "activation_id": "A"} if kept else None
    stamp = initialize.make_stamp("A", stamped) if stamped else ""
    with pytest.raises(initialize.InitializeError, match=refused) as err:
        initialize.check_grid_id(declared, identity, stamp)
    for grid in [g for g in (declared, kept, stamped) if g]:
        assert grid in str(err.value), "the refusal names both ids"


@pytest.mark.spec("req-tap-bake-identity-declared-3")
@pytest.mark.parametrize(
    ("declared", "kept", "stamp"),
    [
        (NAMED, None, ""),  # an empty installation adopts it
        (NAMED, NAMED, f"tap-installation:A grid:{NAMED}"),
        (NAMED, NAMED, "tap-installation:A"),  # a stamp from before the grid id: tied by the activation id
        (None, NAMED, f"tap-installation:A grid:{NAMED}"),
        (None, None, ""),
        (NAMED, None, "a comment someone else wrote"),
    ],
)  # fmt: skip
def test_the_same_id_everywhere_is_adopted(declared: str | None, kept: str | None, stamp: str) -> None:
    identity = {"grid_id": kept, "activation_id": "A"} if kept else None
    initialize.check_grid_id(declared, identity, stamp)


@pytest.mark.spec("req-tap-bake-identity-declared-3")
def test_a_stamp_from_before_the_grid_id_is_rewritten_with_it(
    store: initialize.StateStore, cluster: dict[str, Any], tmp_path: Path
) -> None:
    initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=tmp_path / "a.env")
    kept = store.read()
    assert kept is not None
    cluster.update(relations=50, tap_schema=True, stamp=initialize.STAMP_PREFIX + kept["activation_id"], stamps=[])
    assert initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=tmp_path / "b.env") == "finish"
    assert cluster["stamp"] == initialize.make_stamp(kept["activation_id"], kept["grid_id"])


@pytest.mark.parametrize("found", ["", "tap-installation:another-activation", "someone else's comment"])
def test_only_this_activations_old_stamp_is_given_the_grid_id(
    store: initialize.StateStore, cluster: dict[str, Any], tmp_path: Path, found: str
) -> None:
    """An active volume over an unstamped database, or one another activation stamped, refuses: nothing stamped, no hand-off (PR 1751, Codex 1)."""
    initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=tmp_path / "a.env")
    cluster.update(stamp=found, stamps=[])
    with pytest.raises(initialize.InitializeError):
        initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=tmp_path / "b.env")
    assert cluster["stamps"] == [], f"stamped a database the volume was never tied to: {cluster['stamps']}"
    assert cluster["stamp"] == found
    assert not (tmp_path / "b.env").exists(), "no hand-off for a database this volume was never tied to"


@pytest.mark.spec("req-tap-bake-identity-declared-2")
def test_a_pointer_or_environment_key_is_never_minted_onto_the_volume(
    store: initialize.StateStore, cluster: dict[str, Any], tmp_path: Path
) -> None:
    """The key lives where the record points: the volume holds the passwords and the grid id, no key."""
    handoff = tmp_path / "a.env"
    assert initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=False, handoff=handoff) == "activated"
    identity = store.read()
    assert identity is not None and "secret_key" not in identity
    assert identity["owner_password"] and identity["grid_id"] and "SECRET_KEY" not in _handoff(handoff)
    cluster.update(relations=50, tap_schema=True)
    assert initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=False, handoff=tmp_path / "b.env") == "finish"
    kept = store.read()
    assert kept is not None and "secret_key" not in kept


@pytest.mark.spec("req-tap-bake-installation-identity-1")
def test_mint_keeps_the_key_it_minted(store: initialize.StateStore, cluster: dict[str, Any], tmp_path: Path) -> None:
    initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=tmp_path / "a.env")
    first = store.read()
    assert first is not None and len(first["secret_key"]) >= 80
    cluster.update(relations=50, tap_schema=True)

    def must_not_mint() -> dict[str, Any]:
        raise AssertionError("a kept key is never minted again")

    initialize.run(
        store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=tmp_path / "b.env",
        minter=must_not_mint,
    )  # fmt: skip
    kept = store.read()
    assert kept is not None and kept["secret_key"] == first["secret_key"]


@pytest.mark.spec("req-tap-bake-identity-declared-2")
def test_a_record_moving_between_mint_and_a_pointer_keeps_or_mints_once(
    store: initialize.StateStore, cluster: dict[str, Any], tmp_path: Path
) -> None:
    """mint -> pointer: the kept key stays, unused. pointer -> mint: one key is minted, then kept."""
    initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=tmp_path / "a.env")
    minted = store.read()
    assert minted is not None
    cluster.update(relations=50, tap_schema=True)
    initialize.run(store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=False, handoff=tmp_path / "b.env")
    assert store.read() == minted, "a key minted earlier is left in place, not removed and not re-minted"

    fresh = tmp_path / "fresh"
    fresh.mkdir(mode=0o700)
    other = initialize.StateStore(fresh)
    cluster.update(relations=0, tap_schema=False, stamp="")
    initialize.run(other, initialize.Target(URL), declared_grid_id=None, mint_secret_key=False, handoff=tmp_path / "c.env")
    cluster.update(relations=50, tap_schema=True)
    initialize.run(other, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=tmp_path / "d.env")
    once = other.read()
    assert once is not None and len(once["secret_key"]) >= 80
    initialize.run(other, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=tmp_path / "e.env")
    again = other.read()
    assert again is not None and again["secret_key"] == once["secret_key"]


@pytest.mark.spec("req-tap-bake-identity-declared-2")
@pytest.mark.parametrize(("source", "minted"), [("mint", True), ("secret", False), ("environment", False)])
def test_the_initializer_mints_a_key_only_for_a_mint_declaration(
    source: str, minted: bool, store: initialize.StateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tap import installation_identity
    from tap.installation_identity import IdentityDeclaration

    declaration = IdentityDeclaration("box", "mint", source, "tap.installation:secret_key" if source == "secret" else "")
    seen: dict[str, Any] = {}
    monkeypatch.setattr(initialize, "_store_from_env", lambda: store)
    monkeypatch.setattr(installation_identity, "read_record", lambda profile_id: {})
    monkeypatch.setattr(installation_identity, "parse_declaration", lambda record, profile_id: declaration)
    monkeypatch.setattr(initialize, "run", lambda *args, **kwargs: seen.update(kwargs) or "finish")
    assert initialize.main(["run"]) == 0
    assert seen["mint_secret_key"] is minted and seen["declared_grid_id"] is None
    assert seen["mint"] == (), "a record with no minted entry asks the initializer to mint nothing"


def test_the_stamp_round_trips() -> None:
    stamp = initialize.make_stamp("A", NAMED)
    assert initialize.parse_stamp(stamp) == ("tap-installation:A", NAMED)
    assert initialize.parse_stamp("tap-installation:A") == ("tap-installation:A", "")
    assert initialize.parse_stamp("someone else's comment") == ("", "")
