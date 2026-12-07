"""Check the sharded line's records: every shard reported, each test ran exactly once (tap.shard_record).

Stdlib only, so the shard-check job runs it on a bare runner. See ``tap.shard_record`` for what a
record holds and why (req-dev-validation-product-line-lanes-15).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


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
        seen: dict[str, int] = {}
        for r in group:
            for nodeid in r["kept"]:
                seen[nodeid] = seen.get(nodeid, 0) + 1
        twice = sorted(n for n, c in seen.items() if c > 1)
        missing = sorted(collected - set(seen))
        if twice:
            problems.append(
                f"collection {digest[:12]}: {len(twice)} test(s) ran in more than one shard, e.g. {twice[:3]}"
            )
        if missing:
            problems.append(
                f"collection {digest[:12]}: {len(missing)} collected test(s) ran in no shard, e.g. {missing[:3]}"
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
        print(f"shard coverage: {count} record(s); every collection ran once across {args.shards} shard(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
