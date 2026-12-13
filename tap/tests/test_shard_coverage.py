"""The shard coverage check (tap.shard_coverage, req-dev-validation-product-line-lanes-15)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from tap.shard_coverage import check

FULL = ("t.py::a", "t.py::b", "t.py::c", "t.py::d")


def _digest(collected: tuple[str, ...]) -> str:
    return hashlib.sha256("\n".join(sorted(collected)).encode("utf-8")).hexdigest()


def _write(root: Path, group: int, kept: list[str], collected: tuple[str, ...] = FULL, digest: str = "") -> None:
    collection = digest or _digest(collected)
    record = {"group": group, "collection": collection, "collected": sorted(collected), "kept": sorted(kept)}
    (root / f"shard-record-{group}-{len(list(root.iterdir()))}.json").write_text(json.dumps(record), encoding="utf-8")


@pytest.mark.spec("req-dev-validation-product-line-lanes-15")
def test_a_partition_passes(tmp_path: Path) -> None:
    _write(tmp_path, 1, ["t.py::a", "t.py::c"])
    _write(tmp_path, 2, ["t.py::b"])
    _write(tmp_path, 3, ["t.py::d"])
    assert check(tmp_path, 3) == []


@pytest.mark.spec("req-dev-validation-product-line-lanes-15")
@pytest.mark.parametrize(
    ("shards", "expected"),
    [
        ([(1, ["t.py::a", "t.py::b"]), (2, ["t.py::c"])], "selected by no shard"),
        ([(1, ["t.py::a", "t.py::b"]), (2, ["t.py::b", "t.py::c", "t.py::d"])], "more than one shard"),
        ([(1, ["t.py::a", "t.py::b"]), (1, ["t.py::c", "t.py::d"])], "expected 1..2 once each"),
    ],
    ids=["a test selected nowhere", "a test selected twice", "a group missing and one repeated"],
)
def test_what_breaks_a_partition_is_named(tmp_path: Path, shards: list[tuple[int, list[str]]], expected: str) -> None:
    for group, kept in shards:
        _write(tmp_path, group, kept)
    assert any(expected in problem for problem in check(tmp_path, 2))


@pytest.mark.spec("req-dev-validation-product-line-lanes-15")
def test_no_records_is_a_failure_not_a_pass(tmp_path: Path) -> None:
    assert check(tmp_path, 3)


@pytest.mark.spec("req-dev-validation-product-line-lanes-15")
def test_a_selected_test_that_was_never_collected_fails(tmp_path: Path) -> None:
    """Review of PR# 1846 - tap: a kept id outside the collection was not rejected."""
    _write(tmp_path, 1, ["t.py::a", "t.py::b", "t.py::z"])
    _write(tmp_path, 2, ["t.py::c", "t.py::d"])
    assert any("never collected" in problem for problem in check(tmp_path, 2))


@pytest.mark.spec("req-dev-validation-product-line-lanes-15")
def test_records_that_disagree_on_the_collection_fail(tmp_path: Path) -> None:
    """Records under one digest must hold the collection that digest names, every one of them."""
    _write(tmp_path, 1, ["t.py::a", "t.py::b"])
    _write(tmp_path, 2, ["t.py::c", "t.py::d"], collected=(*FULL, "t.py::e"), digest=_digest(FULL))
    assert any("disagree on what was collected" in problem for problem in check(tmp_path, 2))


@pytest.mark.spec("req-dev-validation-product-line-lanes-15")
def test_a_shard_record_holds_hashes_never_test_ids(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """George, 2026-12-13 (tap#1855): the record is published, and an id can carry a value built at
    collection time, so it records each id's sha256; the check still proves the partition."""
    from types import SimpleNamespace

    from tap import shard_record
    from tap.shard_coverage import opaque

    monkeypatch.setenv(shard_record.ENV, str(tmp_path))
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    items = [SimpleNamespace(nodeid=n) for n in FULL]
    config = SimpleNamespace(getoption=lambda name, default=None: 1)
    hook = shard_record.pytest_collection_modifyitems(config, items)  # type: ignore[arg-type]
    next(hook)
    items[:] = items[:2]
    with pytest.raises(StopIteration):
        next(hook)
    (path,) = tmp_path.glob("shard-record-1-*.json")
    text = path.read_text(encoding="utf-8")
    assert not any(n in text for n in FULL)
    record = json.loads(text)
    assert record["kept"] == sorted(opaque(n) for n in FULL[:2])
    assert record["collected"] == sorted(opaque(n) for n in FULL)
    assert record["collection"] == hashlib.sha256("\n".join(sorted(opaque(n) for n in FULL)).encode()).hexdigest()
