"""Check the sharded line's records: every shard reported, each collected test selected by exactly one shard.

This proves the split, not execution: a record is written at collection time, so whether each
selected test then passed is the shard's own pytest verdict, which the gate also needs (tap.shard_record).

Stdlib only, so the shard-check job runs it on a bare runner. See ``tap.shard_record`` for what a
record holds and why (req-dev-validation-product-line-lanes-15). A record holds no test id, only
``opaque(id)``, so a problem names a hash: to find the test, hash the collected ids the same way.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any


def opaque(nodeid: str) -> str:
    """What a shard record holds for a test: its node id's sha256, never the id itself.

    A node id can carry a value a test builds at collection time, which no tree scan saw, and the
    record is published as an artifact (George, 2026-12-13, tap#1855). The check needs only identity.
    """
    return hashlib.sha256(nodeid.encode("utf-8")).hexdigest()


def check(record_dir: Path, shards: int) -> list[str]:
    """Every problem with the shards' records; empty when they partition every collection."""
    records = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(record_dir.rglob("shard-record-*.json"))]
    if not records:
        return [f"no shard records under {record_dir}: the shards did not record what they ran"]
    problems = []
    by_collection: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        by_collection.setdefault(record["collection"], []).append(record)
    for digest, group in sorted(by_collection.items()):
        groups = sorted(r["group"] for r in group)
        if groups != list(range(1, shards + 1)):
            problems.append(f"collection {digest[:12]}: shard groups {groups}, expected 1..{shards} once each")
        collected = set(group[0]["collected"])
        digest_of = hashlib.sha256("\n".join(sorted(collected)).encode("utf-8")).hexdigest()
        if digest_of != digest or any(sorted(r["collected"]) != sorted(collected) for r in group):
            problems.append(f"collection {digest[:12]}: the records disagree on what was collected")
        seen: dict[str, int] = {}
        for r in group:
            for nodeid in r["kept"]:
                seen[nodeid] = seen.get(nodeid, 0) + 1
        twice = sorted(n for n, c in seen.items() if c > 1)
        missing = sorted(collected - set(seen))
        stray = sorted(set(seen) - collected)
        if twice:
            problems.append(
                f"collection {digest[:12]}: {len(twice)} test(s) selected by more than one shard, e.g. {twice[:3]}"
            )
        if missing:
            problems.append(
                f"collection {digest[:12]}: {len(missing)} collected test(s) selected by no shard, e.g. {missing[:3]}"
            )
        if stray:
            problems.append(
                f"collection {digest[:12]}: {len(stray)} selected test(s) were never collected, e.g. {stray[:3]}"
            )
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tap.shard_coverage", description=__doc__.split("\n\n")[0])
    parser.add_argument("--check", type=Path, required=True, metavar="DIR")
    parser.add_argument("--shards", type=int, required=True)
    args = parser.parse_args(argv)
    problems = check(args.check, args.shards)
    for problem in problems:
        sys.stderr.write(f"shard coverage: {problem}\n")
    if not problems:
        count = len({r for p in args.check.rglob("shard-record-*.json") for r in [p.name]})
        print(
            f"shard coverage: {count} record(s); every collected test selected by exactly one of {args.shards} shard(s)"
        )
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
