"""The claim tool's body is one importable module, and an empty check is not a pass
(req-tap-traceability-minting-5)."""

from __future__ import annotations

from pathlib import Path

import pytest

import tap.implements_tag as implements_tag

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.spec("req-tap-traceability-minting-5")
def test_the_wrapper_runs_the_module_and_embeds_no_body() -> None:
    wrapper = (ROOT / "scripts" / "implements-tag").read_text(encoding="utf-8")
    assert 'exec "${_run[@]}" -m tap.implements_tag "$@"' in wrapper
    assert "<<'PY'" not in wrapper and "from tap.spec_trace import" not in wrapper


@pytest.mark.spec("req-tap-traceability-minting-5")
def test_a_check_that_finds_no_claims_fails(monkeypatch, capsys) -> None:
    monkeypatch.chdir(ROOT)
    monkeypatch.setattr(implements_tag, "collect_claims", lambda *_: ([], []))
    with pytest.raises(SystemExit) as done:
        implements_tag.main(["--check"])
    assert done.value.code == 1
    assert "NO CLAIMS" in capsys.readouterr().out


@pytest.mark.spec("req-tap-traceability-minting-5")
def test_a_check_over_the_real_tree_counts_its_claims(monkeypatch, capsys) -> None:
    monkeypatch.chdir(ROOT)
    with pytest.raises(SystemExit) as done:
        implements_tag.main(["--check"])
    out = capsys.readouterr().out
    assert done.value.code == 0, out
    assert int(out.split(" claim(s)", 1)[0].split()[-1]) > 0
