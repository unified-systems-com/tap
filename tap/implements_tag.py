"""Mint, check and re-stamp implementation claims: the body of `scripts/implements-tag`.

Run as a module wherever the tree is: ``python -m tap.implements_tag --check`` from the repository
root, on the host through the wrapper (which picks CI's Python minor, req-tap-traceability-
minting-4) or in the stack (``scripts/dc exec -T web uv run --no-sync python -m tap.implements_tag
--check``). It is a module so nothing has to extract it from the wrapper: a heredoc copied out of
the wrapper once ran as an empty script, which "passed" having checked nothing. For the same
reason ``--check`` refuses when it finds no claims at all.

Usage: ``<rid> [role]`` prints a pre-hashed claim line; ``--check`` lists every malformed,
invalid, outdated, drifted or unstamped claim; ``--resync <path>`` re-stamps a file's claims.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path

from tap.spec_trace import (
    CLAIM_ROLES,
    CODE_HASH_PLACEHOLDER,
    collect_claims,
    drifted_claims,
    invalid_claims,
    load_corpus,
    malformed_claims,
    python_scan_roots,
    stale_claims,
)


def main(argv: Sequence[str] | None = None) -> None:
    """Run the command in `argv` (default: the process arguments) from the repository root."""
    repo_root = Path.cwd()
    args = sys.argv[1:] if argv is None else list(argv)

    if not args:
        print("usage: scripts/implements-tag <rid> [role] | --check | --resync <path>", file=sys.stderr)
        sys.exit(2)

    # --- --check -------------------------------------------------------------------------
    if args[0] == "--check":
        problems = 0
        for m in malformed_claims(repo_root):
            print(f"MALFORMED  {m.where(repo_root)}  |  {m.text}")
            problems += 1
        for claim, why in invalid_claims(repo_root):
            print(f"INVALID    {claim.where(repo_root)}  |  {claim.rid} — {why}")
            problems += 1
        for claim, expected in stale_claims(repo_root):
            print(f"OUTDATED   {claim.where(repo_root)}  |  {claim.rid} @{claim.recorded_hash} -> @{expected}")
            problems += 1
        for claim in drifted_claims(repo_root):
            if claim.unstamped:
                print(f"UNSTAMPED  {claim.where(repo_root)}  |  {claim.rid} — minted, never resynced; run --resync")
            else:
                print(
                    f"DRIFTED    {claim.where(repo_root)}  |  {claim.rid} code @{claim.recorded_code_hash} "
                    f"-> @{claim.code_hash}"
                )
            problems += 1
        claims, _ = collect_claims(repo_root, python_scan_roots(repo_root))
        if not claims:
            # A check that found nothing checked nothing: a wrong root, an empty scan or a broken
            # invocation must not read as "all current" (a heredoc run empty once did, tap#1824 sibling).
            print(f"NO CLAIMS  found under {repo_root}: the check ran over nothing, so it is not a pass.")
            problems += 1
        if problems == 0:
            print(f"{len(claims)} claim(s), all well-formed, resolving and current.")
        sys.exit(1 if problems else 0)

    # --- --resync ------------------------------------------------------------------------
    if args[0] == "--resync":
        if len(args) < 2:
            print("--resync needs a path", file=sys.stderr)
            sys.exit(2)
        target = Path(args[1]).resolve()
        corpus = load_corpus(repo_root)
        claims, _ = collect_claims(repo_root, python_scan_roots(repo_root))
        # Line-addressed, not whole-file replace: two scopes in one file can carry byte-identical
        # claim strings (same rid, both unstamped) while needing DIFFERENT code hashes, and a
        # global replace would stamp both sites with the first scope's digest.
        lines = target.read_text(encoding="utf-8").splitlines(keepends=True)
        rewritten = 0
        for claim in claims:
            if claim.path.resolve() != target:
                continue
            requirement = corpus.requirements.get(claim.rid)
            # An unresolvable rid is invalid_claims' finding; keep its spec hash as recorded.
            spec_hash = requirement.content_hash if requirement is not None else claim.recorded_hash
            old = f"{claim.rid}@{claim.recorded_hash}/{claim.recorded_code_hash}"
            new = f"{claim.rid}@{spec_hash}/{claim.code_hash}"
            index = claim.lineno - 1
            if old == new or not (0 <= index < len(lines)) or old not in lines[index]:
                continue
            lines[index] = lines[index].replace(old, new)
            rewritten += 1
            print(
                f"resynced {claim.rid} ({claim.qualname}): "
                f"@{claim.recorded_hash}/{claim.recorded_code_hash} -> @{spec_hash}/{claim.code_hash}"
            )
        if rewritten:
            target.write_text("".join(lines), encoding="utf-8")
            print(f"\n{rewritten} claim(s) re-stamped in {args[1]}.")
            print("Re-verify the implementation against the requirement text before committing —")
            print("the re-stamp records that you checked, it does not check for you.")
        else:
            print(f"no stale, drifted or unstamped claims in {args[1]}")
        sys.exit(0)

    # --- mint ----------------------------------------------------------------------------
    rid = args[0]
    role = args[1] if len(args) > 1 else "derivation"

    if role not in CLAIM_ROLES:
        print(f"unknown role {role!r} — must be one of {', '.join(sorted(CLAIM_ROLES))}", file=sys.stderr)
        sys.exit(2)

    corpus = load_corpus(repo_root)
    requirement = corpus.requirements.get(rid)
    if requirement is None:
        if rid in corpus.defined:
            print(f"{rid} is an acceptance criterion, not a requirement — claim its parent.", file=sys.stderr)
        else:
            print(f"{rid} is not defined in any spec.", file=sys.stderr)
        sys.exit(2)

    print(
        f"TAP-IMPLEMENTS: {rid}@{requirement.content_hash}/{CODE_HASH_PLACEHOLDER} ({role}) — <why this is the one derivation>"
    )
    print(
        "after pasting into the docstring, stamp the code hash:  scripts/implements-tag --resync <file>",
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
