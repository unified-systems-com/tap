"""Ratchet-baseline ownership: every grandfathered violation names an open issue.

TAP-IMPLEMENTS: req-dev-validation-baseline-owner@36ca9468e385/668d91176aeb (derivation) — the one reader of
    baseline owner headers and the one harvest of owner citations, for the guard and the nightly.

A ratchet baseline freezes known violations so its guard fails only new ones. That is honest only
while someone owns the frozen set: tap_viz once froze ten plugin-route violations under tap#425,
tap#425 closed for an unrelated fix, and the baseline stayed for months. The maintainer ruled on
2026-12-19 (unified-systems-com/tap#2070): "every ratchet baseline entry cites an issue, with a
nightly check that fails when the issue closes".

Stdlib-only, so the nightly runs it on the runner's interpreter:

* `header_owner`: a line-per-entry baseline carries exactly one `# Baseline-owner:` line in its
  leading comment block, naming `owner/repo#n`, or `none` while the file is empty. The per-commit
  `baseline-owners` guard runs it over every baseline.
* `harvest`: every citation the nightly resolves: the baseline headers, the cold-boot known-broken
  manifest's `issue` fields, and each `owner/repo#n` in a pytest skip/xfail reason or a
  module-level string constant of a core test module. A frozen set or a quarantine in a test
  needs no registry. `python -m tap.baseline_owners` prints one `<citation>\\t<where>` per line.

A citation is always the full `owner/repo#n`: a shorthand would infer a repository from nothing.
"""

from __future__ import annotations

import ast
import json
import re
import sys
from itertools import takewhile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

#: Line-per-entry baselines outside `tap/guards/baselines/` (every file there is one, at any depth).
EXTRA_BASELINES = ("tap/tests/_json_file_baseline.txt",)
KNOWN_BROKEN = "tap_boot/tap_boot.cold_boot_gate_known_broken.json"

CITATION = re.compile(r"(?<![\w./-])[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+#[1-9][0-9]*\b")
_OWNER_LINE = re.compile(r"^#\s*Baseline-owner:\s*(\S*)")
#: Calls whose arguments carry a skip or xfail reason: `pytest.mark.xfail(...)`, `pytest.skip(...)`, ...
_REASON_CALLS = frozenset({"xfail", "skip", "skipif", "importorskip"})


def is_citation(text: object) -> bool:
    """True when `text` is a string holding exactly one `owner/repo#n`."""
    return isinstance(text, str) and CITATION.fullmatch(text) is not None


def baseline_files(repo_root: Path = REPO_ROOT) -> list[Path]:
    """Every line-per-entry ratchet baseline this repository commits."""
    found = sorted(p for p in (repo_root / "tap/guards/baselines").rglob("*") if p.is_file())
    return found + [repo_root / rel for rel in EXTRA_BASELINES]


def header_owner(text: str) -> tuple[str | None, str | None]:
    """(the owner citation or None, what is wrong or None) for one baseline's text."""
    lines = [line.strip() for line in text.splitlines()]
    owners = [(i, m[1]) for i, line in enumerate(lines) if (m := _OWNER_LINE.match(line))]
    head = sum(1 for _ in takewhile(lambda line: line.startswith("#"), lines))
    entries = sum(1 for line in lines if line and not line.startswith("#"))
    if len(owners) != 1 or owners[0][0] >= head:
        where = " (outside the leading comment block)" if owners and owners[0][0] >= head else ""
        return None, (
            "needs exactly one `# Baseline-owner: owner/repo#n` line in its leading comment block "
            f"(`none` while it is empty); it has {len(owners)}{where}"
        )
    value = owners[0][1]
    if value == "none":
        return None, f"names no owner but freezes {entries} entr(y/ies); cite their issue" if entries else None
    if not is_citation(value):
        return None, f"owner `{value}` is neither `none` nor a full `owner/repo#n`"
    if not entries:
        return None, f"is drained but still names {value}: set `# Baseline-owner: none` and close {value}"
    return value, None


def header_problems(paths: list[Path], repo_root: Path = REPO_ROOT) -> list[str]:
    """`<path>: <problem>` for each baseline whose owner header is missing or malformed, or that does not exist."""
    problems = []
    for path in paths:
        where = path.relative_to(repo_root).as_posix() if path.is_relative_to(repo_root) else str(path)
        problem = header_owner(path.read_text(encoding="utf-8"))[1] if path.is_file() else "does not exist"
        if problem:
            problems.append(f"{where}: {problem}")
    return problems


def _strings(node: ast.AST) -> list[tuple[int, str]]:
    """(line, text) of each string literal under `node`, f-string parts included."""
    return [(n.lineno, n.value) for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def _call_name(call: ast.Call) -> str:
    func = call.func
    return func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""


def module_citations(text: str) -> list[tuple[int, str]]:
    """(line, citation) for each `owner/repo#n` in a skip/xfail reason or a module-level string constant."""
    tree = ast.parse(text)
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _call_name(node) in _REASON_CALLS:
            found += [s for arg in (*node.args, *node.keywords) for s in _strings(arg)]
    for stmt in tree.body:
        if isinstance(stmt, (ast.Assign, ast.AnnAssign)) and stmt.value is not None:
            found += _strings(stmt.value)
    return sorted({(line, c) for line, value in found for c in CITATION.findall(value)})


def harvest(repo_root: Path = REPO_ROOT) -> list[tuple[str, str]]:
    """(citation, where) for every owner the nightly must find open. A source it cannot read raises."""
    cited: list[tuple[str, str]] = []
    for path in baseline_files(repo_root):
        owner, problem = header_owner(path.read_text(encoding="utf-8"))
        if problem:
            raise ValueError(f"{path.relative_to(repo_root).as_posix()}: {problem}")
        if owner:
            cited.append((owner, f"{path.relative_to(repo_root).as_posix()} (Baseline-owner)"))
    manifest = json.loads((repo_root / KNOWN_BROKEN).read_text(encoding="utf-8"))
    for index, entry in enumerate(manifest["entries"]):
        if not is_citation(entry.get("issue")):
            raise ValueError(f"{KNOWN_BROKEN} entries[{index}] has no `issue` naming owner/repo#n")
        cited.append((entry["issue"], f"{KNOWN_BROKEN} entries[{index}]"))
    for top in sorted(p for p in repo_root.iterdir() if p.is_dir() and (p.name == "tap" or p.name.startswith("tap_"))):
        for path in sorted(set(top.rglob("tests/**/*.py"))):
            rel = path.relative_to(repo_root).as_posix()
            cited += [(c, f"{rel}:{line}") for line, c in module_citations(path.read_text(encoding="utf-8"))]
    return cited


def main() -> int:
    """Print every harvested citation as `<citation>\\t<where>`, for the nightly to resolve."""
    for citation, where in harvest():
        sys.stdout.write(f"{citation}\t{where}\n")
    return 0


__all__ = [
    "CITATION",
    "EXTRA_BASELINES",
    "KNOWN_BROKEN",
    "baseline_files",
    "harvest",
    "header_owner",
    "header_problems",
    "is_citation",
    "main",
    "module_citations",
]


if __name__ == "__main__":
    raise SystemExit(main())
