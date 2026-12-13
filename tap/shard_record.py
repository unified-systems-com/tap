"""Proof that the core_ci line's shards selected the whole suite, once (req-dev-validation-product-line-lanes-15).

A sharded line splits the core walk with pytest-split, and each shard is green on its own. Green
shards prove nothing about coverage: a shard set that skipped a group, or two shards that split
against different timing data, can omit tests and still pass (review of PR# 1846 - tap). So each
shard records, per pytest invocation, the tests collected before the split and the ones it kept,
and the shard-check job proves the shards are a partition of the collection.

Loaded on the sharded lane with ``-p tap.shard_record`` and ``TAP_SHARD_RECORD=<dir>``. The record
is written by one process per invocation: the only one, or xdist worker ``gw0`` (every worker
collects the same items and applies the same split). pytest-split is the only deselection in this
lane; anything else that deselects would make the union fall short, and the check fails closed.

Ids are recorded as ``tap.shard_coverage.opaque(id)``, their sha256, never as text: the record is
published, and an id can carry a value built at collection time that no scan saw (tap#1855).

The check lives in ``tap.shard_coverage`` (stdlib only, for a bare runner)::

    python -m tap.shard_coverage --check <dir with every shard's records> --shards N
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Generator
from pathlib import Path

import pytest

from tap.shard_coverage import opaque

ENV = "TAP_SHARD_RECORD"


def _recording() -> bool:
    return bool(os.environ.get(ENV)) and os.environ.get("PYTEST_XDIST_WORKER", "gw0") == "gw0"


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> Generator[None]:
    if not _recording():
        yield
        return
    collected = [opaque(item.nodeid) for item in items]
    yield
    kept = [opaque(item.nodeid) for item in items]
    full = sorted(collected)
    digest = hashlib.sha256("\n".join(full).encode("utf-8")).hexdigest()
    out = Path(os.environ[ENV])
    out.mkdir(parents=True, exist_ok=True)
    group = config.getoption("group", default=None)
    record = {"group": group, "collection": digest, "collected": full, "kept": sorted(kept)}
    (out / f"shard-record-{group}-{digest[:12]}.json").write_text(json.dumps(record), encoding="utf-8")
