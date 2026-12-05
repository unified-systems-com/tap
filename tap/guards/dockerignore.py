"""Image build-context guard — `specs/spec-cicd-hardening.md` (`req-cicd-image-context-4`).

The repository's `.dockerignore` keeps test inputs that name vulnerable software on purpose out of the
published images (`req-cicd-image-context`). Every line of it is there for a numbered reason of the
section's Reason Register, so this guard parses the file and fails on:

* a pattern outside a block, or in a block with no reason comment line;
* a block whose last comment line is not `# spec: <RID>`;
* a `# spec:` line naming a RID that is not a row of the Reason Register
  (`req-cicd-image-context-reason-<n>`);
* a `#` on a pattern line (Docker reads it as part of the pattern, not as a comment);
* a pattern that matches no path of the tree (a stale line), unless it is in the local-state block
  (`req-cicd-image-context-reason-3`), `.gitignore` effectively ignores the same pattern (no later
  `!` re-include that could un-ignore it), and the Docker pattern covers at least git's scope
  (`**/name` for a git pattern that matches at any depth): that names untracked local state, which a
  clean checkout never holds.

A block is one or more comment lines, then the patterns they explain, then a blank line
(`req-cicd-image-context-3`). The pattern matcher follows Docker's own rules closely enough for the
shapes this file uses: `*` and `?` stay inside one path segment, `**` crosses segments, a leading `!`
re-includes, a leading `/` and a trailing `/` are dropped (Docker cleans each pattern, so `name/`
also matches a file or a symlink called `name`; the local-state block writes `tap_secrets` without the
slash anyway, since in a session worktree it is a symlink), and a pattern that names a directory
matches everything below it. Symlinks are tree entries of their own, never followed.

The tree is read with a filesystem walk rather than `git ls-files`, so the guard runs in the container
(a worktree's `.git` file points at a host path the container cannot see) and in a plain checkout alike.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable

from tap.guards.base import REPO_ROOT, Guard, defined_requirement_rids

REASON_PREFIX = "req-cicd-image-context-reason-"
#: The one reason whose patterns name untracked local state, so the only block the stale-line exemption covers.
LOCAL_STATE_REASON = "req-cicd-image-context-reason-3"
_SPEC_LINE = re.compile(r"^#\s*spec:\s*(\S+)\s*$")
_REASON_RID = re.compile(r"^req-cicd-image-context-reason-\d+$")

# Directories that are never part of the tracked tree; pruned from the walk.
_PRUNE = {".git", ".venv", "node_modules", "__pycache__", ".mypy_cache", ".pytest_cache", ".ruff_cache"}


def _pattern_regex(pattern: str) -> re.Pattern[str]:
    """Translate one Docker ignore pattern into a regex over a `/`-separated repository path."""
    pattern = pattern.lstrip("!").lstrip("/").rstrip("/")
    out: list[str] = []
    i = 0
    while i < len(pattern):
        ch = pattern[i]
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif ch == "*":
            out.append("[^/]*")
            i += 1
        elif ch == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(ch))
            i += 1
    # A pattern also covers everything below a directory it names.
    return re.compile("^" + "".join(out) + "(?:/.*)?$")


def _normalized(pattern: str) -> str:
    """A pattern's comparable form: no leading `!`, `/` or `**/`, and no trailing `/`."""
    pattern = pattern.lstrip("!").lstrip("/").rstrip("/")
    return pattern.removeprefix("**/")


def _git_anchored(pattern: str) -> bool:
    """Whether git reads this `.gitignore` pattern from the root rather than at any depth.

    Read from the raw pattern, before `_normalized` strips anything, following gitignore(5):
    a leading `**/` matches in every directory (`**/.env.local`); otherwise a leading `/` or a
    `/` in the middle anchors it to the root (`/tap_secrets`, `boot/*.json`); a pattern with no
    slash but a trailing one (`.env.local`, `logs/`, `*.secret.json`) matches in every directory.
    """
    body = pattern.rstrip("/")
    if body.startswith("**/"):
        return False
    return body.startswith("/") or "/" in body


#: One `.gitignore` rule, in file order: (normalized form, root-anchored, a `!` re-include).
GitRule = tuple[str, bool, bool]


def gitignore_patterns(text: str) -> tuple[GitRule, ...]:
    """Every rule of a `.gitignore` text, in order, re-includes (`!pattern`) included.

    Order matters: git takes the LAST rule that matches a path, so a `!pattern` below an ignore
    un-ignores what it matches (gitignore(5)). `covers_git_scope` reads the rules that way.
    """
    rules: list[GitRule] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        negated = line.startswith("!")
        body = line[1:] if negated else line
        rules.append((_normalized(body), _git_anchored(body), negated))
    return tuple(rules)


def _git_regex(body: str, anchored: bool) -> re.Pattern[str]:
    """A git rule as a path regex: from the root when anchored, at any depth otherwise."""
    return _pattern_regex(body if anchored else "**/" + body)


def _overlaps(docker_body: str, docker_any_depth: bool, rule: GitRule) -> bool:
    """Whether a git re-include could un-ignore a path the Docker pattern names (conservatively).

    Each pattern is read as a sample path of the other: a re-include that matches the Docker name, or
    that the Docker pattern matches, or one inside or around it, is taken to overlap. A false overlap
    costs an exemption, never a leak.
    """
    body, anchored, _negated = rule
    docker_regex = _pattern_regex(("**/" if docker_any_depth else "") + docker_body)
    git_regex = _git_regex(body, anchored)
    samples = (docker_body, "nested/" + docker_body)
    return (
        any(git_regex.match(sample) for sample in samples)
        or bool(docker_regex.match(body))
        or bool(docker_regex.match("nested/" + body))
        or body.startswith(docker_body + "/")
        or docker_body.startswith(body + "/")
    )


def covers_git_scope(pattern: str, local_state: tuple[GitRule, ...]) -> bool:
    """Whether git's EFFECTIVE result ignores what a `.dockerignore` pattern names, at least at git's scope.

    Docker reads every pattern from the context root, so a root-anchored git pattern is covered by the
    same name, and a depth-free one only by the same name under `**/`. A narrower pattern would let a
    nested copy that git ignores reach `COPY . .`, so it earns no exemption. The Docker pattern's scope
    is read from the raw pattern before its name is normalized, as git's is in `gitignore_patterns`.

    Git takes the last matching rule, so the covering ignore must not be followed by a `!` re-include
    that could match the same paths (`.env.local` then `!.env.local` leaves it tracked): such a name
    is not effectively ignored and earns no exemption.
    """
    docker_any_depth = pattern.lstrip("!").lstrip("/").startswith("**/")
    body = _normalized(pattern)
    covering = [
        i
        for i, (name, anchored, negated) in enumerate(local_state)
        if not negated and name == body and (anchored or docker_any_depth)
    ]
    if not covering:
        return False
    later = local_state[covering[-1] + 1 :]
    return not any(rule[2] and _overlaps(body, docker_any_depth, rule) for rule in later)


def lint_dockerignore(
    text: str,
    reasons: set[str],
    paths: Iterable[str],
    local_state: tuple[GitRule, ...] = (),
) -> list[str]:
    """Return one message per defect in a `.dockerignore` text; an empty list means it conforms.

    TAP-IMPLEMENTS: req-cicd-image-context@634a87edbeb7/4dce59102d43 (enforcement) — the one predicate
        deciding whether a `.dockerignore` line has its reason and spec line, names a Reason Register
        row, carries no trailing `#`, and matches a path of the tree.

    Args:
        text: The file's contents.
        reasons: The RIDs of the Reason Register's rows.
        paths: Repository-relative `/`-separated paths a pattern may match.
        local_state: The repository's `.gitignore` rules (`gitignore_patterns`). A pattern of the
            local-state block (`req-cicd-image-context-reason-3`) that git EFFECTIVELY ignores, over at
            least git's scope (`covers_git_scope`, re-includes honoured), names state that is never
            tracked, so a clean checkout has nothing for it to match; the stale-line check skips it.
            A pattern under any other reason gets no such exemption.
    """
    defects: list[str] = []
    path_list = list(paths)
    comments: list[str] = []
    patterns: list[tuple[int, str]] = []
    block_spec: dict[int, str] = {}

    def close_block() -> None:
        if not patterns:
            comments.clear()
            return
        first_line, first_pattern = patterns[0]
        if not comments:
            defects.append(f"line {first_line}: pattern {first_pattern!r} has no reason comment line above it")
        else:
            spec = _SPEC_LINE.match(comments[-1])
            if spec is None:
                defects.append(
                    f"line {first_line}: the block of {first_pattern!r} does not end its comment lines with "
                    f"'# spec: <RID>' naming a Reason Register row"
                )
            else:
                block_spec.update((number, spec.group(1)) for number, _ in patterns)
                if spec.group(1) not in reasons:
                    defects.append(
                        f"line {first_line}: '# spec: {spec.group(1)}' names no row of the Reason Register "
                        f"(known: {', '.join(sorted(reasons)) or 'none'})"
                    )
                if len(comments) < 2:
                    defects.append(
                        f"line {first_line}: the block of {first_pattern!r} has a spec line but no reason "
                        f"sentence above it"
                    )
        comments.clear()
        patterns.clear()

    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line:
            close_block()
        elif line.startswith("#"):
            if patterns:
                # A comment after patterns starts a new block.
                close_block()
            comments.append(line)
        else:
            patterns.append((number, line))
            if "#" in line:
                defects.append(
                    f"line {number}: '#' on pattern line {line!r}; Docker reads it as part of the pattern, "
                    f"so a trailing comment silently breaks the match"
                )
    close_block()

    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#") or "#" in line:
            continue
        if (
            not line.startswith("!")
            and block_spec.get(number) == LOCAL_STATE_REASON
            and covers_git_scope(line, local_state)
        ):
            continue
        regex = _pattern_regex(line)
        if not any(regex.match(p) for p in path_list):
            defects.append(f"line {number}: pattern {line!r} matches no path of the tree (a stale line)")
    return defects


def _tree_paths(base: os.PathLike[str] | str = REPO_ROOT) -> list[str]:
    """Every entry Docker would send from `base`: files, and symlinks as entries of their own.

    A symlink to a directory (a session worktree's `tap_secrets`) is listed as itself and never
    followed, as the build context carries it: `os.walk` puts it among the directories and does not
    descend into it.
    """
    paths: list[str] = []
    for root, dirs, files in os.walk(base):
        rel_root = os.path.relpath(root, base)
        prefix = "" if rel_root == "." else rel_root.replace(os.sep, "/") + "/"
        paths.extend(prefix + d for d in dirs if os.path.islink(os.path.join(root, d)))
        dirs[:] = sorted(d for d in dirs if d not in _PRUNE and not os.path.islink(os.path.join(root, d)))
        paths.extend(prefix + f for f in files)
    return paths


class DockerignoreGuard(Guard):
    slug = "dockerignore-reasons"
    map_row = "Image build context (.dockerignore)"
    rid = "req-cicd-image-context-4"
    description = (
        "A scanner reads an image as an inventory and cannot tell a fixture that names vulnerable software "
        "on purpose from an install, so the .dockerignore keeps those out, and a list nobody can explain "
        "rots. This fails a line with no reason or spec line, a spec line naming no Reason Register row, a "
        "trailing # that Docker would read as pattern text, or a pattern that matches nothing."
    )

    def check(self) -> None:
        reasons = {rid for rid in defined_requirement_rids() if _REASON_RID.match(rid)}
        text = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")
        local_state = gitignore_patterns((REPO_ROOT / ".gitignore").read_text(encoding="utf-8"))
        defects = lint_dockerignore(text, reasons, _tree_paths(), local_state)
        assert not defects, (  # nosec B101
            ".dockerignore breaks req-cicd-image-context-3/-4:\n  "
            + "\n  ".join(defects)
            + "\n\nEach block is a reason sentence, a '# spec: req-cicd-image-context-reason-<n>' line naming a "
            "row of the Reason Register in specs/spec-cicd-hardening.md, then its patterns. Add the reason "
            "to the register before citing it."
        )
