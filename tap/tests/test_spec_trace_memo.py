"""The memoised traceability derivations reuse a result only while every input is unchanged (`req-tap-tree-scanner-memo`).

Each case changes one input the derivation reads and asserts the next call sees it. A memo
that missed any of these would let a guard pass on a tree it no longer reads, so each one
is the deliberate violation the memo must not hide.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tap import spec_trace
from tap.source_scan import EmptyScanRootError, content_fingerprint
from tap.spec_trace import (
    collect_citations,
    collect_claims,
    collect_spec_markers,
    load_corpus,
    python_scan_roots,
)

_SPEC = """\
# Example Spec

### Alpha
----
RID: `req-memo-alpha`

Status: `Implemented`

Alpha does a thing.

#### Acceptance Criteria

| ACID | Title | Status | Description |
| --- | --- | --- | --- |
| req-memo-alpha-1 | First | Implemented | A testable condition. |
"""

_CLAIMED = '''\
def alpha():
    """Alpha.

    TAP-IMPLEMENTS: req-memo-alpha@000000000000/000000000000 (derivation) — the alpha.
    """
'''

_MARKED = """\
import pytest


@pytest.mark.spec("req-memo-alpha-1")
def test_alpha():
    pass
"""


def _tree(tmp_path: Path) -> Path:
    (tmp_path / "specs").mkdir(parents=True)
    (tmp_path / "specs" / "spec-memo.md").write_text(_SPEC, encoding="utf-8")
    (tmp_path / "tap").mkdir()
    (tmp_path / "tap" / "sample.py").write_text("x = 1\n", encoding="utf-8")
    return tmp_path


@pytest.fixture(autouse=True)
def _empty_memo(monkeypatch):
    monkeypatch.setattr(spec_trace, "_MEMO", {})
    monkeypatch.setattr(spec_trace, "_CORPUS_MEMO", None)


@pytest.mark.spec("req-tap-tree-scanner-memo-1")
def test_a_repeat_call_reuses_the_held_result(tmp_path: Path) -> None:
    tree = _tree(tmp_path)
    assert load_corpus(tree) is load_corpus(tree)


@pytest.mark.spec("req-tap-tree-scanner-memo-2")
def test_a_spec_edit_reparses(tmp_path: Path) -> None:
    tree = _tree(tmp_path)
    assert "req-memo-beta" not in load_corpus(tree).requirements
    spec = tree / "specs" / "spec-memo.md"
    spec.write_text(_SPEC + "\n### Beta\n----\nRID: `req-memo-beta`\n\nStatus: `Proposed`\n\nBeta.\n", encoding="utf-8")
    assert "req-memo-beta" in load_corpus(tree).requirements


@pytest.mark.spec("req-tap-tree-scanner-memo-2")
def test_a_same_size_edit_with_the_old_mtime_reparses(tmp_path: Path) -> None:
    """The key is the bytes, not the clock: an edit that keeps the size and the mtime still counts."""
    tree = _tree(tmp_path)
    spec = tree / "specs" / "spec-memo.md"
    stat = spec.stat()
    assert load_corpus(tree).requirements["req-memo-alpha"].status == "Implemented"
    spec.write_text(_SPEC.replace("`Implemented`", "`Unevidenced`", 1), encoding="utf-8")
    os.utime(spec, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert spec.stat().st_size == stat.st_size
    assert load_corpus(tree).requirements["req-memo-alpha"].status == "Unevidenced"


@pytest.mark.spec("req-tap-tree-scanner-memo-2")
def test_a_new_spec_file_reparses(tmp_path: Path) -> None:
    tree = _tree(tmp_path)
    load_corpus(tree)
    (tree / "specs" / "spec-other.md").write_text("RID: `req-memo-other`\n\nStatus: `Proposed`\n", encoding="utf-8")
    assert "req-memo-other" in load_corpus(tree).requirements


@pytest.mark.spec("req-tap-tree-scanner-memo-2")
def test_a_non_python_payload_appearing_clears_its_problem(tmp_path: Path) -> None:
    """The corpus's one read outside the specs — a `Trace: non-python` payload's existence — is part of the key."""
    tree = _tree(tmp_path)
    spec = tree / "specs" / "spec-memo.md"
    spec.write_text(
        _SPEC.replace("Alpha does a thing.", "Alpha does a thing.\n\nTrace: non-python — docker/thing.sh"),
        encoding="utf-8",
    )
    assert any("docker/thing.sh" in problem for problem in load_corpus(tree).trace_problems)
    (tree / "docker").mkdir()
    (tree / "docker" / "thing.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    assert not any("docker/thing.sh" in problem for problem in load_corpus(tree).trace_problems)


@pytest.mark.spec("req-tap-tree-scanner-memo-2")
def test_another_root_is_not_served_the_held_corpus(tmp_path: Path) -> None:
    first = _tree(tmp_path / "one")
    second = _tree(tmp_path / "two")
    (second / "specs" / "spec-memo.md").write_text(_SPEC.replace("alpha", "gamma"), encoding="utf-8")
    assert "req-memo-alpha" in load_corpus(first).requirements
    assert "req-memo-gamma" in load_corpus(second).requirements


@pytest.mark.spec("req-tap-tree-scanner-memo-3")
def test_the_symlink_refusal_still_fires_on_a_held_corpus(tmp_path: Path) -> None:
    """The input walk re-runs every call, so its fail-closed refusals are never skipped by a hit."""
    tree = _tree(tmp_path)
    load_corpus(tree)
    outside = tmp_path.parent / f"{tmp_path.name}-outside.md"
    outside.write_text(_SPEC, encoding="utf-8")
    (tree / "specs" / "spec-linked.md").symlink_to(outside)
    with pytest.raises(ValueError, match="symlinked spec paths refused"):
        load_corpus(tree)


@pytest.mark.spec("req-tap-tree-scanner-memo-2")
def test_a_python_edit_recollects_claims_and_markers(tmp_path: Path) -> None:
    tree = _tree(tmp_path)
    roots = python_scan_roots(tree)
    assert collect_claims(tree, roots) == ([], [])
    assert collect_spec_markers(roots) == []
    (tree / "tap" / "sample.py").write_text(_CLAIMED, encoding="utf-8")
    (tree / "tap" / "test_marked.py").write_text(_MARKED, encoding="utf-8")
    claims, _ = collect_claims(tree, roots)
    assert [claim.rid for claim in claims] == ["req-memo-alpha"]
    assert [marker.token for marker in collect_spec_markers(roots)] == ["req-memo-alpha-1"]


@pytest.mark.spec("req-tap-tree-scanner-memo-2")
def test_a_markdown_edit_recollects_citations(tmp_path: Path) -> None:
    tree = _tree(tmp_path)
    roots = python_scan_roots(tree)
    before = {c.token for c in collect_citations(tree, roots)}
    assert "req-memo-cited" not in before
    (tree / "AGENTS.md").write_text("See `req-memo-cited`.\n", encoding="utf-8")
    assert "req-memo-cited" in {c.token for c in collect_citations(tree, roots)}


@pytest.mark.spec("req-tap-tree-scanner-memo-3")
def test_an_emptied_scan_root_still_raises(tmp_path: Path) -> None:
    tree = _tree(tmp_path)
    roots = python_scan_roots(tree)
    collect_claims(tree, roots)
    (tree / "tap" / "sample.py").unlink()
    with pytest.raises(EmptyScanRootError):
        collect_claims(tree, roots)


@pytest.mark.spec("req-tap-tree-scanner-memo-4")
def test_a_caller_cannot_change_the_held_lists(tmp_path: Path) -> None:
    tree = _tree(tmp_path)
    (tree / "tap" / "sample.py").write_text(_CLAIMED, encoding="utf-8")
    roots = python_scan_roots(tree)
    claims, _ = collect_claims(tree, roots)
    claims.clear()
    assert len(collect_claims(tree, roots)[0]) == 1


@pytest.mark.spec("req-tap-tree-scanner-memo-2")
def test_the_fingerprint_separates_names_and_bytes(tmp_path: Path) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_bytes(b"xy")
    b.write_bytes(b"")
    first = content_fingerprint([a, b])
    a.write_bytes(b"x")
    b.write_bytes(b"y")
    assert content_fingerprint([a, b]) != first, "moving a byte across a file boundary must change the key"
    assert content_fingerprint([b, a]) != content_fingerprint([a, b])
    b.unlink()
    assert content_fingerprint([a, b]) != content_fingerprint([a])


@pytest.mark.spec("req-tap-tree-scanner-memo-2")
def test_a_payload_removed_during_the_parse_is_not_held_as_clean(tmp_path: Path, monkeypatch) -> None:
    """The key is the existence the parse saw, so a payload deleted just after the parse re-derives next call."""
    tree = _tree(tmp_path)
    (tree / "specs" / "spec-memo.md").write_text(
        _SPEC.replace("Alpha does a thing.", "Alpha does a thing.\n\nTrace: non-python — docker/thing.sh"),
        encoding="utf-8",
    )
    (tree / "docker").mkdir()
    payload = tree / "docker" / "thing.sh"
    payload.write_text("#!/bin/sh\n", encoding="utf-8")
    parse = spec_trace._load_corpus_uncached

    def parse_then_delete(repo_root, observed=None):
        corpus = parse(repo_root, observed)
        payload.unlink()
        return corpus

    monkeypatch.setattr(spec_trace, "_load_corpus_uncached", parse_then_delete)
    assert not load_corpus(tree).trace_problems
    monkeypatch.setattr(spec_trace, "_load_corpus_uncached", parse)
    assert any("docker/thing.sh" in problem for problem in load_corpus(tree).trace_problems)


@pytest.mark.spec("req-tap-tree-scanner-memo-4")
def test_a_caller_cannot_change_the_held_corpus(tmp_path: Path) -> None:
    tree = _tree(tmp_path)
    corpus = load_corpus(tree)
    with pytest.raises(TypeError):
        corpus.requirements["req-memo-forged"] = corpus.requirements["req-memo-alpha"]  # type: ignore[index]
    assert "req-memo-forged" not in load_corpus(tree).requirements
