"""Secrets an installation mints for itself (req-tap-bake-minted-secrets, tap#1904)."""

from __future__ import annotations

import json
import stat
from pathlib import Path
from typing import Any

import pytest

from tap import initialize, installation_identity, minted_secrets
from tap.minted_secrets import FOUND, MINTED, MintedSecretError, MintEntry
from tap.tests.test_initialize import URL, cluster, store  # noqa: F401 - fixtures

ENTRY = MintEntry(scope="auth", key="agent-oauth", kind="oidc_signing_key", note="The agent sign-in server's key")


def _record(**entry: Any) -> dict[str, Any]:
    base = {"scope": "auth", "key": "agent-oauth", "kind": "oidc_signing_key", "note": "n", "source": "mint"}
    return {"secrets": [{**base, **entry}]}


@pytest.mark.spec("req-tap-bake-minted-secrets-1")
def test_an_absent_secret_is_minted_as_a_private_envelope(tmp_path: Path) -> None:
    assert minted_secrets.ensure(tmp_path, [ENTRY]) == [(ENTRY, MINTED)]
    path = minted_secrets.envelope_path(tmp_path, "auth", "agent-oauth")
    assert path == tmp_path / "secrets" / "auth" / "agent-oauth.secret.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    envelope = json.loads(path.read_text())
    assert (envelope["scope"], envelope["key"], envelope["kind"]) == ("auth", "agent-oauth", "oidc_signing_key")
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.serialization import load_pem_private_key

    key = load_pem_private_key(envelope["data"]["private_key_pem"].encode(), password=None)
    assert isinstance(key, rsa.RSAPrivateKey)
    assert key.key_size == minted_secrets.OIDC_SIGNING_KEY_BITS >= 2048
    assert not list(path.parent.glob(".*")), "no temporary file is left beside it"


@pytest.mark.spec("req-tap-bake-minted-secrets-5")
def test_a_second_start_keeps_the_key_byte_for_byte(tmp_path: Path) -> None:
    minted_secrets.ensure(tmp_path, [ENTRY])
    path = minted_secrets.envelope_path(tmp_path, "auth", "agent-oauth")
    first, first_mtime = path.read_bytes(), path.stat().st_mtime_ns
    assert minted_secrets.ensure(tmp_path, [ENTRY]) == [(ENTRY, FOUND)]
    assert path.read_bytes() == first and path.stat().st_mtime_ns == first_mtime


@pytest.mark.spec("req-tap-bake-minted-secrets-6")
def test_a_valid_secret_placed_by_other_means_is_not_replaced(tmp_path: Path) -> None:
    """Whoever put it there, an earlier boot or a person restoring a volume: it is kept."""
    other = tmp_path / "elsewhere"
    minted_secrets.ensure(other, [ENTRY])
    placed = minted_secrets.envelope_path(other, "auth", "agent-oauth").read_bytes()
    path = minted_secrets.envelope_path(tmp_path, "auth", "agent-oauth")
    path.parent.mkdir(parents=True)
    path.write_bytes(placed)
    assert minted_secrets.ensure(tmp_path, [ENTRY]) == [(ENTRY, FOUND)]
    assert path.read_bytes() == placed


@pytest.mark.spec("req-tap-bake-minted-secrets-7")
@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (b"{ not json", "cannot be read"),
        (b"[]", "is not a secret envelope"),
        (json.dumps({"scope": "auth", "key": "agent-oauth", "kind": "github_pat", "data": {}}).encode(), "names kind"),
        (
            json.dumps({"scope": "auth", "key": "agent-oauth", "kind": "oidc_signing_key", "data": {}}).encode(),
            "holds no private_key_pem",
        ),
        (
            json.dumps(
                {"scope": "auth", "key": "agent-oauth", "kind": "oidc_signing_key", "data": {"private_key_pem": "x"}}
            ).encode(),
            "not a readable unencrypted PEM",
        ),
    ],
)
def test_a_damaged_stored_secret_stops_and_is_left_as_it_was(tmp_path: Path, content: bytes, reason: str) -> None:
    path = minted_secrets.envelope_path(tmp_path, "auth", "agent-oauth")
    path.parent.mkdir(parents=True)
    path.write_bytes(content)
    with pytest.raises(MintedSecretError, match=reason) as refused:
        minted_secrets.ensure(tmp_path, [ENTRY])
    assert "nothing was minted" in str(refused.value)
    assert path.read_bytes() == content


@pytest.mark.spec("req-tap-bake-minted-secrets-7")
def test_a_link_in_the_secrets_place_is_refused_not_followed(tmp_path: Path) -> None:
    target = tmp_path / "target.json"
    target.write_text("{}")
    path = minted_secrets.envelope_path(tmp_path, "auth", "agent-oauth")
    path.parent.mkdir(parents=True)
    path.symlink_to(target)
    with pytest.raises(MintedSecretError, match="not a regular file"):
        minted_secrets.ensure(tmp_path, [ENTRY])
    assert target.read_text() == "{}"


@pytest.mark.spec("req-tap-bake-minted-secrets-2")
def test_two_installations_hold_different_keys(tmp_path: Path) -> None:
    for name in ("a", "b"):
        minted_secrets.ensure(tmp_path / name, [ENTRY])
    a, b = (
        json.loads(minted_secrets.envelope_path(tmp_path / n, "auth", "agent-oauth").read_text())["data"]
        for n in ("a", "b")
    )
    assert a["private_key_pem"] != b["private_key_pem"]


@pytest.mark.spec("req-tap-bake-minted-secrets-3")
def test_only_a_kind_with_a_generator_can_be_minted() -> None:
    assert minted_secrets.mint_entries(_record()) == (
        MintEntry(scope="auth", key="agent-oauth", kind="oidc_signing_key", note="n"),
    )
    assert sorted(minted_secrets.GENERATORS) == ["oidc_signing_key"]
    with pytest.raises(MintedSecretError, match="kind 'github_pat' has no generator"):
        minted_secrets.mint_entries(_record(kind="github_pat"))
    # The Django key is minted only by identity.secret_key "mint".
    with pytest.raises(MintedSecretError, match="kind 'django_secret_key' has no generator"):
        minted_secrets.mint_entries(_record(kind="django_secret_key"))


def test_entries_of_other_sources_are_not_minted() -> None:
    record = {"secrets": [{"scope": "auth", "key": "k", "kind": "github_pat", "note": "n", "source": "disk"}]}
    assert minted_secrets.mint_entries(record) == ()
    assert minted_secrets.mint_entries({}) == ()


@pytest.mark.parametrize("bad", [{"scope": "../x"}, {"key": "a/b"}, {"scope": ""}])
def test_an_entry_that_could_leave_the_volume_is_refused(bad: dict[str, str]) -> None:
    with pytest.raises(MintedSecretError):
        minted_secrets.mint_entries(_record(**bad))


@pytest.mark.spec("req-tap-bake-minted-secrets")
def test_an_identity_pointer_may_not_name_a_minted_entry() -> None:
    record = {
        "identity": {"grid_id": "mint", "secret_key": {"secret": "tap.installation:secret_key"}},
        "secrets": [
            {
                "scope": "tap.installation",
                "key": "secret_key",
                "kind": "django_secret_key",
                "note": "n",
                "source": "mint",
            }
        ],
    }
    with pytest.raises(installation_identity.IdentityError, match='declare identity.secret_key "mint"'):
        installation_identity.parse_declaration(record, "p")


@pytest.mark.spec("req-tap-bake-minted-secrets-5")
def test_the_initializer_mints_once_and_a_restart_finds_it(
    store: initialize.StateStore,  # noqa: F811
    cluster: dict[str, Any],  # noqa: F811
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    handoff = tmp_path / "installation.env"
    target = initialize.Target(URL)
    with caplog.at_level("INFO"):
        initialize.run(store, target, declared_grid_id=None, mint_secret_key=True, handoff=handoff, mint=(ENTRY,))
    path = minted_secrets.envelope_path(store.root, "auth", "agent-oauth")
    first = path.read_bytes()
    assert "secret auth:agent-oauth (kind oidc_signing_key): minted once" in caplog.text
    assert "BEGIN PRIVATE KEY" not in caplog.text
    cluster.update(relations=50, tap_schema=True, rekeys=[], stamps=[])
    caplog.clear()
    with caplog.at_level("INFO"):
        assert (
            initialize.run(store, target, declared_grid_id=None, mint_secret_key=True, handoff=handoff, mint=(ENTRY,))
            == "finish"
        )
    assert path.read_bytes() == first
    assert "secret auth:agent-oauth (kind oidc_signing_key): found in the installation volume" in caplog.text


@pytest.mark.spec("req-tap-bake-minted-secrets-7")
def test_the_initializer_stops_on_a_damaged_secret_and_writes_no_handoff(
    store: initialize.StateStore,  # noqa: F811
    cluster: dict[str, Any],  # noqa: F811
    tmp_path: Path,
) -> None:
    handoff = tmp_path / "installation.env"
    path = minted_secrets.envelope_path(store.root, "auth", "agent-oauth")
    path.parent.mkdir(parents=True)
    path.write_text("damaged")
    with pytest.raises(MintedSecretError, match="cannot be read"):
        initialize.run(
            store, initialize.Target(URL), declared_grid_id=None, mint_secret_key=True, handoff=handoff, mint=(ENTRY,)
        )
    assert path.read_text() == "damaged" and not handoff.exists()
