"""Pointer envelopes from a record's secrets section (req-tap-aws-secrets, tap#1498)."""

from __future__ import annotations

import json
import stat
from collections.abc import Mapping

import pytest

from tap.runtime_secrets import find_secret_file, load_secret_envelope
from tap.secret_pointers import SecretPointerError, main, pointer_envelopes, write_pointer_envelopes

PREFIX = "tap/acme/"


def _record(*entries: Mapping[str, object]) -> dict[str, object]:
    return {"version": 1, "secrets": list(entries)}


def _aws(key: str = "collector", secret_id: str = "tap/acme/github") -> dict[str, object]:
    return {
        "scope": "github_core",
        "key": key,
        "kind": "github_pat",
        "note": "read-only PAT",
        "source": "aws_secrets_manager",
        "secret_id": secret_id,
    }


@pytest.mark.spec("req-boot-required-secrets-9", "req-tap-aws-secrets-1")
def test_a_pointer_carries_identity_and_locator_but_no_value(tmp_path):
    disk = {"scope": "auth", "key": "okta", "kind": "oidc_client", "note": "n", "source": "disk"}
    written = write_pointer_envelopes(pointer_envelopes(_record(_aws(), disk), prefix=PREFIX), tmp_path)
    assert [p.relative_to(tmp_path).as_posix() for p in written] == ["github_core/collector.secret.json"]
    env = load_secret_envelope(find_secret_file(tmp_path, "github_core", "collector"))
    assert env.data == {} and env.kind == "github_pat"
    assert env.metadata["source"] == "aws_secrets_manager"
    assert env.metadata["source_ref"] == {"secret_id": "tap/acme/github"}
    assert stat.S_IMODE(written[0].stat().st_mode) == 0o600


@pytest.mark.spec("req-boot-required-secrets-9", "req-tap-aws-secrets-2")
@pytest.mark.parametrize(
    "secret_id",
    ["tap/other/github", "arn:aws-us-gov:secretsmanager:us-gov-west-1:123456789012:secret:tap/acme/x"],
)
def test_a_secret_outside_the_prefix_or_an_arn_is_refused(secret_id):
    with pytest.raises(SecretPointerError):
        pointer_envelopes(_record(_aws(secret_id=secret_id)), prefix=PREFIX)


def test_the_prefix_is_required():
    with pytest.raises(SecretPointerError, match="prefix is required"):
        pointer_envelopes(_record(_aws()), prefix="  ")


@pytest.mark.spec("req-boot-required-secrets-9")
def test_a_later_run_removes_only_the_pointers_it_generated(tmp_path):
    write_pointer_envelopes(pointer_envelopes(_record(_aws("a"), _aws("b")), prefix=PREFIX), tmp_path)
    hand = tmp_path / "github_core" / "manual.secret.json"
    hand.write_text(json.dumps({"scope": "github_core", "key": "manual", "kind": "k", "data": {"t": "x"}}))
    write_pointer_envelopes(pointer_envelopes(_record(_aws("a")), prefix=PREFIX), tmp_path)
    names = sorted(p.name for p in tmp_path.rglob("*.secret.json"))
    assert names == ["a.secret.json", "manual.secret.json"]


def test_the_command_writes_into_the_secrets_root(tmp_path, monkeypatch, capsys):
    record = tmp_path / "r.boot.json"
    record.write_text(json.dumps(_record(_aws())))
    out = tmp_path / "secrets"
    monkeypatch.setenv("TAP_SECRETS_ROOT", str(out))
    assert main(["--record", str(record), "--prefix", PREFIX]) == 0
    assert [p.name for p in out.rglob("*.secret.json")] == ["collector.secret.json"]


def test_the_command_refuses_without_a_secrets_root(tmp_path, monkeypatch, capsys):
    record = tmp_path / "r.boot.json"
    record.write_text(json.dumps(_record(_aws())))
    monkeypatch.delenv("TAP_SECRETS_ROOT", raising=False)
    assert main(["--record", str(record), "--prefix", PREFIX]) == 1
    assert "TAP_SECRETS_ROOT is not set" in capsys.readouterr().err


def test_the_command_refuses_without_writing(tmp_path, monkeypatch, capsys):
    record = tmp_path / "r.boot.json"
    record.write_text(json.dumps(_record(_aws(secret_id="tap/other/x"))))
    out = tmp_path / "secrets"
    monkeypatch.setenv("TAP_SECRETS_ROOT", str(out))
    assert main(["--record", str(record), "--prefix", PREFIX]) == 1
    assert "outside the prefix" in capsys.readouterr().err
    assert not list(out.rglob("*.secret.json")) if out.exists() else True


@pytest.mark.spec("req-boot-required-secrets-9")
@pytest.mark.parametrize("field,value", [("scope", "../etc"), ("key", "../../passwd"), ("key", "a/b")])
def test_a_scope_or_key_that_is_not_a_plain_name_is_refused(tmp_path, field, value):
    entry = _aws()
    entry[field] = value
    with pytest.raises(SecretPointerError, match="plain name"):
        pointer_envelopes(_record(entry), prefix=PREFIX)


@pytest.mark.spec("req-boot-required-secrets-9")
@pytest.mark.parametrize("where", ["github_core", "elsewhere"])
def test_a_hand_made_envelope_with_the_same_identity_blocks_the_write(tmp_path, where):
    hand = tmp_path / where / "collector.secret.json"
    hand.parent.mkdir(parents=True)
    original = {"scope": "github_core", "key": "collector", "kind": "github_pat", "data": {"token": "on-disk"}}
    hand.write_text(json.dumps(original))
    with pytest.raises(SecretPointerError, match="hand-made envelope"):
        write_pointer_envelopes(pointer_envelopes(_record(_aws()), prefix=PREFIX), tmp_path)
    assert json.loads(hand.read_text()) == original, "the provisioned credential is untouched"
    assert sorted(p.name for p in tmp_path.rglob("*.secret.json")) == ["collector.secret.json"]


@pytest.mark.spec("req-tap-aws-secrets-2")
@pytest.mark.parametrize("prefix", ["tap/acme", "tap/acme/"])
def test_the_prefix_is_a_segment_boundary_not_a_string_prefix(prefix):
    # tap#1782: under "tap/acme", a sibling installation "tap/acme-other" is outside.
    with pytest.raises(SecretPointerError, match="outside the prefix"):
        pointer_envelopes(_record(_aws(secret_id="tap/acme-other/github")), prefix=prefix)
    assert pointer_envelopes(_record(_aws()), prefix=prefix)[0]["metadata"]["source_ref"] == {
        "secret_id": "tap/acme/github"
    }


@pytest.mark.parametrize("prefix", ["tap/acme//", "tap//acme/", "/tap/acme"])
def test_a_prefix_with_an_empty_segment_is_refused(prefix):
    # Normalising "tap/acme//" to "tap/acme/" would widen the namespace, so an empty segment is refused.
    with pytest.raises(SecretPointerError, match="empty path segment"):
        pointer_envelopes(_record(_aws()), prefix=prefix)


def test_a_prefix_of_only_slashes_is_refused():
    with pytest.raises(SecretPointerError, match="prefix is required"):
        pointer_envelopes(_record(_aws()), prefix="/")


def test_a_hand_made_file_at_the_destination_is_never_overwritten(tmp_path):
    # tap#1782: the identity check misses a file that declares another identity.
    hand = tmp_path / "github_core" / "collector.secret.json"
    hand.parent.mkdir(parents=True)
    original = {"scope": "other", "key": "thing", "kind": "github_pat", "data": {"token": "on-disk"}}
    hand.write_text(json.dumps(original))
    with pytest.raises(SecretPointerError, match="hand-made file at its destination"):
        write_pointer_envelopes(pointer_envelopes(_record(_aws()), prefix=PREFIX), tmp_path)
    assert json.loads(hand.read_text()) == original


def test_a_pointer_this_module_generated_is_rewritten(tmp_path):
    envs = pointer_envelopes(_record(_aws()), prefix=PREFIX)
    write_pointer_envelopes(envs, tmp_path)
    [path] = write_pointer_envelopes(envs, tmp_path)
    assert json.loads(path.read_text())["metadata"]["generated_by"] == "tap.secret_pointers"


@pytest.mark.parametrize("link", ["scope", "file"])
def test_a_symlinked_destination_is_refused(tmp_path, link):
    root, elsewhere = tmp_path / "root", tmp_path / "elsewhere"
    root.mkdir()
    elsewhere.mkdir()
    if link == "scope":
        (root / "github_core").symlink_to(elsewhere, target_is_directory=True)
    else:
        (root / "github_core").mkdir()
        (root / "github_core" / "collector.secret.json").symlink_to(elsewhere / "target.json")
    with pytest.raises(SecretPointerError, match="through a symlink"):
        write_pointer_envelopes(pointer_envelopes(_record(_aws()), prefix=PREFIX), root)
    assert not list(elsewhere.iterdir())


def test_a_file_that_appears_while_pointers_are_written_is_kept(tmp_path, monkeypatch):
    # Nothing is at the destination when planned; a credential appears before the write.
    import tempfile

    real = tempfile.mkstemp
    dest = tmp_path / "github_core" / "collector.secret.json"

    def mkstemp_then_race(*args, **kwargs):
        dest.write_text('{"data": {"token": "provisioned"}}')
        return real(*args, **kwargs)

    monkeypatch.setattr(tempfile, "mkstemp", mkstemp_then_race)
    with pytest.raises(SecretPointerError, match="appeared"):
        write_pointer_envelopes(pointer_envelopes(_record(_aws()), prefix=PREFIX), tmp_path)
    assert json.loads(dest.read_text()) == {"data": {"token": "provisioned"}}
    assert not list(dest.parent.glob(".*.tmp")), "the staging file is cleaned up"


def test_a_preexisting_staging_name_cannot_loosen_the_mode(tmp_path):
    (tmp_path / "github_core").mkdir()
    stale = tmp_path / "github_core" / "collector.secret.json.tmp"
    stale.write_text("{}")
    stale.chmod(0o666)
    [path] = write_pointer_envelopes(pointer_envelopes(_record(_aws()), prefix=PREFIX), tmp_path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
