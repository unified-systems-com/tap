"""Ratchet-baseline ownership — every grandfathered violation names an open issue.

TAP-IMPLEMENTS: req-dev-validation-baseline-owner@4db70eaedfa6/d49982a4d11c (derivation) — the one parser of baseline
    owner citations, read by the per-commit guard and by the nightly resolution.

A ratchet baseline freezes known violations so the guard fails only new ones. That is honest
only while someone owns the frozen set. A baseline that cites no issue, or cites one that
has since closed, becomes permanent by default: tap_viz once froze ten plugin-route
violations under tap#425, tap#425 closed for an unrelated fix, and the baseline stayed for
months (maintainer ruling Q126c, 2026-12-19, unified-systems-com/tap#2070).

The rule has two halves:

* **Offline, every CI run** (`check_offline`, via the `baseline-owners` guard): every
  baseline declares its owner explicitly, and every citation is well formed.
* **Nightly** (`resolve`, via `.github/workflows/baseline-owners-nightly.yml`): every cited
  issue still exists, is an issue rather than a pull request, and is open.

How a baseline declares its owner. Nothing is inferred from absence:

* **Line-per-entry text baselines** carry exactly one header line, either
  ``# Baseline-owner: per-entry`` (each entry ends ``<entry>  # owner/repo#n``) or
  ``# Baseline-owner: owner/repo#n`` (one tracking issue owns the whole file, for a large
  homogeneous drain). A file-wide owner is allowed only while the file has entries. A drained
  file switches to ``per-entry`` in the same change that closes the drain issue.
* **The cold-boot known-broken manifest** (JSON) carries an ``"issue": "owner/repo#n"`` on
  every entry.
* **In-code baselines** (a frozen set in a test module) sit beside a module-level string
  constant ``<NAME>_OWNER = "owner/repo#n"``.

Citations are always written out in full (``owner/repo#n``), never ``tap#n``. A shorthand
would be a default repository inferred from nothing.

Stdlib-only and Django-free: the nightly runs it on a bare runner interpreter, and the GitHub
lookup is injected, so every branch is testable offline.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess  # nosec B404 — one fixed `gh api` argv list, never a shell
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from tap.ratchet import split_baseline_line

REPO_ROOT = Path(__file__).resolve().parents[1]

#: The directory whose every file is a ratchet baseline (discovered, so a new one cannot skip).
BASELINES_DIR = "tap/guards/baselines"
#: Line-per-entry baselines that live outside `BASELINES_DIR`.
EXTRA_TEXT_BASELINES: tuple[str, ...] = ("tap/tests/_json_file_baseline.txt",)
#: JSON manifests whose `entries` each carry an `issue` citation.
JSON_MANIFESTS: tuple[str, ...] = ("tap_boot/tap_boot.cold_boot_gate_known_broken.json",)
#: In-code baselines: (module path, constant name). Each has a `<NAME>_OWNER` citation beside it.
IN_CODE_BASELINES: tuple[tuple[str, str], ...] = (
    ("tap_grid/tests/test_reverse_names.py", "FROZEN_BARE"),
    ("tap_viz/tests/test_models.py", "_PROJECTION_V1_DEBT"),
)

PER_ENTRY = "per-entry"
#: The owner header: its first token is the owner; anything after whitespace is free text.
_OWNER_LINE = re.compile(r"^#\s*Baseline-owner:\s*(?P<value>\S*)")
_CITATION = r"(?P<owner>[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)/(?P<repo>[A-Za-z0-9._-]+)#(?P<number>[1-9][0-9]*)"
_CITATION_FULL = re.compile(rf"^{_CITATION}$")
#: An entry's trailing comment starts with its citation; free text may follow after whitespace.
_CITATION_LEAD = re.compile(rf"^{_CITATION}(?:\s|$)")


@dataclass(frozen=True, order=True)
class IssueRef:
    """One cited issue, always fully qualified."""

    owner: str
    repo: str
    number: int

    def __str__(self) -> str:
        return f"{self.owner}/{self.repo}#{self.number}"


@dataclass(frozen=True)
class Citation:
    """One owner citation: which baseline, which entry (None for a file-wide owner), which issue."""

    baseline: str
    line: int
    entry: str | None
    issue: IssueRef
    #: For a file-wide owner, how many entries it covers.
    covers: int = 1

    def where(self) -> str:
        what = f"entry `{self.entry}`" if self.entry is not None else f"file-wide owner of {self.covers} entr(y/ies)"
        return f"{self.baseline}:{self.line} {what}"


@dataclass(frozen=True)
class Problem:
    """A baseline whose ownership is missing or malformed (the offline half)."""

    baseline: str
    line: int
    message: str

    def __str__(self) -> str:
        return f"{self.baseline}:{self.line}: {self.message}"


def parse_issue_ref(text: str) -> IssueRef | None:
    """`owner/repo#n` (exactly, nothing around it) as an IssueRef, else None."""
    match = _CITATION_FULL.match(text.strip())
    if match is None:
        return None
    return IssueRef(match["owner"], match["repo"], int(match["number"]))


def _lead_issue_ref(comment: str) -> IssueRef | None:
    match = _CITATION_LEAD.match(comment)
    if match is None:
        return None
    return IssueRef(match["owner"], match["repo"], int(match["number"]))


def text_baselines(repo_root: Path) -> list[str]:
    """Every line-per-entry baseline: each file under `BASELINES_DIR` at any depth, plus the named extras."""
    found = sorted(p.relative_to(repo_root).as_posix() for p in (repo_root / BASELINES_DIR).rglob("*") if p.is_file())
    return found + [rel for rel in EXTRA_TEXT_BASELINES if rel not in found]


def header_length(lines: list[str]) -> int:
    """How many leading lines form the baseline's header: the unbroken run of `#` lines at the top.

    The one definition of where a `# Baseline-owner:` line may sit. The parser refuses an
    owner line anywhere else, and every writer that regenerates a baseline keeps this block
    (`render_baseline`), so nothing the parser accepts can be dropped by a sync.
    """
    count = 0
    for line in lines:
        if not line.strip().startswith("#"):
            break
        count += 1
    return count


def render_baseline(previous: str, entries: Iterable[str], *, header: list[str] | None = None) -> str:
    """A regenerated line-per-entry baseline that keeps its owner (`req-dev-validation-baseline-owner-6`).

    `header=None` keeps the previous header block as it stands. A supplied header (a writer
    that owns its own prose, like `--sync-mypy`) gets the previous owner line(s) appended, so
    a sync never drops an owner and never invents one. Each entry that survives keeps its
    trailing citation; a new entry gets none, and the guard asks for one.
    """
    lines = previous.splitlines()
    kept_header = lines[: header_length(lines)]
    if header is None:
        head = kept_header
    else:
        head = list(header) + [line for line in kept_header if _OWNER_LINE.match(line.strip())]
    cited: dict[str, str] = {}
    for line in lines:
        if line.strip() and not line.lstrip().startswith("#"):
            entry, comment = split_baseline_line(line)
            if comment is not None:
                cited[entry] = line.strip()
    body = [cited.get(entry, entry) for entry in entries]
    return "\n".join(head + body) + "\n"


def parse_text_baseline(rel: str, text: str) -> tuple[list[Citation], list[Problem]]:
    """The owner citations of one line-per-entry baseline, and what is wrong with them."""
    citations: list[Citation] = []
    problems: list[Problem] = []
    owner_lines: list[tuple[int, str]] = []
    entries: list[tuple[int, str, str | None]] = []
    all_lines = text.splitlines()
    in_header = header_length(all_lines)
    for number, raw in enumerate(all_lines, start=1):
        stripped = raw.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            match = _OWNER_LINE.match(stripped)
            if match is not None:
                if number > in_header:
                    problems.append(
                        Problem(
                            rel,
                            number,
                            "a `# Baseline-owner:` line must sit in the header (the unbroken run of `#` "
                            "lines at the top of the file); move it there.",
                        )
                    )
                    continue
                owner_lines.append((number, match["value"].strip()))
            continue
        entry, comment = split_baseline_line(stripped)
        entries.append((number, entry, comment))
    if problems:
        return citations, problems

    if not owner_lines:
        problems.append(
            Problem(
                rel,
                1,
                "declares no owner. Add one header line: `# Baseline-owner: per-entry` (each entry ends "
                "`  # owner/repo#n`) or `# Baseline-owner: owner/repo#n` (one tracking issue owns the file).",
            )
        )
        return citations, problems
    if len(owner_lines) > 1:
        lines = ", ".join(str(n) for n, _ in owner_lines)
        problems.append(Problem(rel, owner_lines[1][0], f"declares more than one owner (lines {lines}); keep one."))
        return citations, problems

    owner_line, value = owner_lines[0]
    if value == PER_ENTRY:
        for number, entry, comment in entries:
            issue = _lead_issue_ref(comment) if comment is not None else None
            if issue is None:
                found = f"its comment `{comment}` does not start with one" if comment else "it has none"
                problems.append(
                    Problem(
                        rel,
                        number,
                        f"entry `{entry}` needs an owner citation (`{entry}  # owner/repo#n`); {found}.",
                    )
                )
                continue
            citations.append(Citation(rel, number, entry, issue))
        return citations, problems

    issue = parse_issue_ref(value)
    if issue is None:
        problems.append(
            Problem(
                rel,
                owner_line,
                f"owner `{value}` is neither `{PER_ENTRY}` nor a full `owner/repo#n` citation.",
            )
        )
        return citations, problems
    if not entries:
        problems.append(
            Problem(
                rel,
                owner_line,
                f"is drained but still names a file-wide owner ({issue}). Switch the header to "
                f"`# Baseline-owner: {PER_ENTRY}` and close {issue}.",
            )
        )
        return citations, problems
    for number, entry, comment in entries:
        if comment is not None:
            problems.append(
                Problem(
                    rel,
                    number,
                    f"entry `{entry}` carries its own comment, but {issue} owns the whole file. "
                    "Keep one owner: drop the comment, or switch the file to per-entry.",
                )
            )
    citations.append(Citation(rel, owner_line, None, issue, covers=len(entries)))
    return citations, problems


def parse_json_manifest(rel: str, text: str) -> tuple[list[Citation], list[Problem]]:
    """The `issue` citation of each entry of a known-broken style JSON manifest."""
    citations: list[Citation] = []
    problems: list[Problem] = []
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return citations, [Problem(rel, exc.lineno, f"is not valid JSON: {exc.msg}")]
    entries = data.get("entries") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        return citations, [Problem(rel, 1, "has no `entries` list.")]
    starts = _entry_lines(text)
    for index, entry in enumerate(entries):
        name = entry.get("step", f"entries[{index}]") if isinstance(entry, dict) else f"entries[{index}]"
        line = starts[index]
        raw = entry.get("issue") if isinstance(entry, dict) else None
        issue = parse_issue_ref(raw) if isinstance(raw, str) else None
        if issue is None:
            problems.append(
                Problem(
                    rel, line, f'entry `{name}` (entries[{index}]) needs `"issue": "owner/repo#n"`; it has {raw!r}.'
                )
            )
            continue
        citations.append(Citation(rel, line, str(name), issue))
    return citations, problems


def _entry_lines(text: str) -> list[int]:
    """The 1-based line on which each element of the top-level `entries` array starts.

    The stdlib parser keeps no positions, so this walks the already-validated document with
    `raw_decode`, one top-level value at a time, and records where each `entries` element begins.
    """
    decoder = json.JSONDecoder()
    whitespace = re.compile(r"[ \t\n\r]*")

    def skip(pos: int) -> int:
        match = whitespace.match(text, pos)
        return match.end() if match else pos

    starts: list[int] = []
    pos = skip(text.index("{") + 1)
    while text[pos] != "}":
        key, pos = decoder.raw_decode(text, pos)
        pos = skip(skip(pos) + 1)  # the ':'
        if key == "entries" and text[pos] == "[":
            # A repeated key: json.loads keeps the last one, so the walk does too.
            starts = []
            pos = skip(pos + 1)  # the '['
            while text[pos] != "]":
                starts.append(text.count("\n", 0, pos) + 1)
                _, pos = decoder.raw_decode(text, pos)
                pos = skip(pos)
                if text[pos] == ",":
                    pos = skip(pos + 1)
            pos += 1  # the ']'
        else:
            _, pos = decoder.raw_decode(text, pos)
        pos = skip(pos)
        if text[pos] == ",":
            pos = skip(pos + 1)
    return starts


def parse_in_code_baseline(rel: str, name: str, text: str) -> tuple[list[Citation], list[Problem]]:
    """The `<name>_OWNER` citation beside an in-code baseline constant."""
    owner_name = f"{name}_OWNER"
    found_baseline = False
    #: (line, the assigned expression) of the owner constant, once found.
    owner: tuple[int, ast.expr | None] | None = None
    for node in ast.parse(text).body:
        targets: list[ast.expr] = []
        value: ast.expr | None = None
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        for target in targets:
            if isinstance(target, ast.Name) and target.id == name:
                found_baseline = True
            if isinstance(target, ast.Name) and target.id == owner_name:
                if owner is not None:
                    return [], [
                        Problem(
                            rel,
                            node.lineno,
                            f"`{owner_name}` is assigned more than once (lines {owner[0]} and {node.lineno}); "
                            "a baseline has one owner, so keep one assignment.",
                        )
                    ]
                owner = (node.lineno, value)
    if not found_baseline:
        return [], [
            Problem(rel, 1, f"names no module-level `{name}`; update IN_CODE_BASELINES in tap/baseline_owners.py.")
        ]
    if owner is None:
        return [], [Problem(rel, 1, f'`{name}` is a baseline with no `{owner_name} = "owner/repo#n"` beside it.')]
    line, expr = owner
    literal = expr.value if isinstance(expr, ast.Constant) else None
    issue = parse_issue_ref(literal) if isinstance(literal, str) else None
    if issue is None:
        shown = ast.unparse(expr) if expr is not None else "unassigned"
        return [], [Problem(rel, line, f"`{owner_name}` must be a string literal `owner/repo#n`; it is `{shown}`.")]
    return [Citation(rel, line, name, issue)], []


def collect(repo_root: Path = REPO_ROOT) -> tuple[list[Citation], list[Problem]]:
    """Every owner citation across every registered baseline, and every ownership problem."""
    citations: list[Citation] = []
    problems: list[Problem] = []

    def _take(result: tuple[list[Citation], list[Problem]]) -> None:
        citations.extend(result[0])
        problems.extend(result[1])

    for rel in text_baselines(repo_root):
        path = repo_root / rel
        if not path.is_file():
            problems.append(Problem(rel, 1, "is a registered baseline that does not exist."))
            continue
        _take(parse_text_baseline(rel, path.read_text(encoding="utf-8")))
    for rel in JSON_MANIFESTS:
        path = repo_root / rel
        if not path.is_file():
            problems.append(Problem(rel, 1, "is a registered manifest that does not exist."))
            continue
        _take(parse_json_manifest(rel, path.read_text(encoding="utf-8")))
    for rel, name in IN_CODE_BASELINES:
        path = repo_root / rel
        if not path.is_file():
            problems.append(Problem(rel, 1, f"is a registered in-code baseline (`{name}`) that does not exist."))
            continue
        _take(parse_in_code_baseline(rel, name, path.read_text(encoding="utf-8")))
    return citations, problems


def check_offline(repo_root: Path = REPO_ROOT) -> list[Problem]:
    """The per-commit half: every baseline declares a well-formed owner."""
    return collect(repo_root)[1]


# --- the nightly half -------------------------------------------------------------------------


@dataclass(frozen=True)
class IssueState:
    """What GitHub says about one cited number. `exists=False` means it answered 404."""

    exists: bool
    state: str = ""
    closed_at: str | None = None
    is_pull_request: bool = False


class LookupFailed(RuntimeError):
    """GitHub could not be asked (not a 404). The nightly fails: a check that could not look has not passed."""


IssueLookup = Callable[[IssueRef], IssueState]


def resolve(citations: Iterable[Citation], lookup: IssueLookup) -> list[str]:
    """Each citation whose issue is closed, missing, a pull request, or could not be looked up.

    Each distinct issue is asked once; every citation of a failing issue is reported. A lookup
    that raises anything at all is reported against that issue's citations, and the remaining
    issues are still asked: one bad answer never hides the others.
    """
    by_issue: dict[IssueRef, list[Citation]] = {}
    for citation in citations:
        by_issue.setdefault(citation.issue, []).append(citation)
    failures: list[str] = []
    for issue in sorted(by_issue):
        try:
            state = lookup(issue)
        except LookupFailed as exc:
            reason = f"could not be looked up: {exc}"
        except Exception as exc:  # reported as this issue's failure, never swallowed
            reason = f"could not be looked up: {type(exc).__name__}: {exc}"
        else:
            if not state.exists:
                reason = "does not exist"
            elif state.is_pull_request:
                reason = "is a pull request, not an issue"
            elif state.state.lower() != "open":
                reason = f"is {state.state.lower() or 'not open'}, closed {state.closed_at or 'at an unknown time'}"
            else:
                continue
        for citation in by_issue[issue]:
            failures.append(f"{citation.where()} cites {issue}, which {reason}.")
    return failures


def gh_lookup(issue: IssueRef) -> IssueState:
    """Ask GitHub through the `gh` CLI (the runner's own, authenticated by GH_TOKEN)."""
    # The argv is a fixed list (no shell); owner, repo and number come from a citation already
    # parsed against the owner/repo#n pattern, and `gh` is the runner's own CLI.
    try:
        proc = subprocess.run(  # nosec B603 B607  # nosemgrep
            ["gh", "api", f"repos/{issue.owner}/{issue.repo}/issues/{issue.number}"],
            capture_output=True,
            text=True,
        )
    except OSError as exc:
        raise LookupFailed(f"could not run gh for {issue}: {exc}") from exc
    if proc.returncode != 0:
        if "HTTP 404" in proc.stderr or "HTTP 410" in proc.stderr:
            return IssueState(exists=False)
        raise LookupFailed(proc.stderr.strip() or f"gh exited {proc.returncode} for {issue}")
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise LookupFailed(f"unreadable answer for {issue}: {exc}") from exc
    # Only the documented issue shape is read; anything else is an answer this check cannot trust.
    if not isinstance(data, dict):
        raise LookupFailed(f"unexpected answer for {issue}: a JSON {type(data).__name__}, not an object")
    state, closed_at = data.get("state"), data.get("closed_at")
    if not isinstance(state, str) or not (closed_at is None or isinstance(closed_at, str)):
        raise LookupFailed(f"unexpected answer for {issue}: state={state!r}, closed_at={closed_at!r}")
    return IssueState(exists=True, state=state, closed_at=closed_at, is_pull_request="pull_request" in data)


def main(argv: list[str] | None = None, *, lookup: IssueLookup = gh_lookup, repo_root: Path = REPO_ROOT) -> int:
    """`--check`: the offline half. `--resolve`: offline, then every cited issue must be open."""
    args = sys.argv[1:] if argv is None else argv
    if args not in (["--check"], ["--resolve"]):
        print("usage: python -m tap.baseline_owners --check | --resolve", file=sys.stderr)
        return 2
    citations, problems = collect(repo_root)
    if problems:
        print(f"{len(problems)} baseline ownership problem(s):", file=sys.stderr)
        for problem in problems:
            print(f"  {problem}", file=sys.stderr)
        return 1
    issues = sorted({c.issue for c in citations})
    if args == ["--check"]:
        print(f"{len(citations)} owner citation(s) well formed, naming {len(issues)} issue(s).")
        return 0
    failures = resolve(citations, lookup)
    if failures:
        print(f"{len(failures)} baseline owner citation(s) no longer name an open issue:", file=sys.stderr)
        for failure in failures:
            print(f"  {failure}", file=sys.stderr)
        print(
            "\nA grandfathered violation must always be owned. Re-own each entry with an open issue "
            "(file one tracking issue per baseline), or drain it (req-dev-validation-baseline-owner).",
            file=sys.stderr,
        )
        return 1
    print(f"{len(citations)} owner citation(s) across {len(issues)} issue(s); every issue is open.")
    return 0


__all__ = [
    "BASELINES_DIR",
    "Citation",
    "EXTRA_TEXT_BASELINES",
    "IN_CODE_BASELINES",
    "IssueLookup",
    "IssueRef",
    "IssueState",
    "JSON_MANIFESTS",
    "LookupFailed",
    "PER_ENTRY",
    "Problem",
    "check_offline",
    "collect",
    "gh_lookup",
    "header_length",
    "main",
    "parse_in_code_baseline",
    "parse_issue_ref",
    "parse_json_manifest",
    "parse_text_baseline",
    "render_baseline",
    "resolve",
    "text_baselines",
]


if __name__ == "__main__":
    raise SystemExit(main())
