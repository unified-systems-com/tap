"""Repo-skill conformance guard — `spec-dev-local-execution.md` (`req-dev-localexec-skill-grants`).

A repo skill is local execution twice over: its body is text an agent obeys, and its
frontmatter `allowed-tools` is a grant Claude Code acts on before anyone reads the body. The
Claude Code docs settle what that grant is: it **pre-approves** and never restricts, it lasts
the invoking turn, and a project skill's grant applies even in a `-p` run in a folder nobody
trusted. A Bash rule is a prefix text match, so `Bash(scripts/dc *)` approves anything
`docker compose` can do, `exec` of any program and `run -v /:/host` included.

This guard holds every `*/skills/*/SKILL.md` to the owner-ruled policy (owner rulings
2026-12-04, Q57a–e and Q58a–g): an audience marker, a never list, an operator allow-list, no
grants of read-only built-ins, a source-of-truth note whose spec resolves, the CLAUDE.md table
and count, the house constant-naming rule, and no hedge about whether `allowed-tools` restricts.
The procedure behind it, with the judgement checks a scan cannot make, is the `create-skill` /
`verify-skill` pair under `tap/skills/`.

Two checks started as warnings because existing skills carried a backlog (Q57e): every granted
Bash prefix is used in the body, and every command the body runs is granted, a read-only
built-in, or marked as prompting. `WARN_CHECKS_ENFORCED` flips them to hard failures once the
backlog is drained; the backlog was drained in the change that introduced the guard.

Raises explicitly rather than asserting: a bare ``assert`` vanishes under ``python -O``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from tap.guards.base import REPO_ROOT, Guard

RID = "req-dev-localexec-skill-grants"

#: Q57e: the two body/grant cross-checks hard-fail once the backlog is drained (it is).
WARN_CHECKS_ENFORCED = True

AUDIENCES = ("development", "operator", "both")

#: Frontmatter keys the Claude Code skills reference and the Agent Skills spec document.
#: Claude Code ignores a misspelt key without an error, so an unknown key is a defect.
DOCUMENTED_KEYS = frozenset(
    {
        "name",
        "description",
        "license",
        "compatibility",
        "metadata",
        "allowed-tools",
        "disallowed-tools",
        "when_to_use",
        "argument-hint",
        "arguments",
        "disable-model-invocation",
        "user-invocable",
        "model",
        "effort",
        "context",
        "agent",
        "hooks",
        "paths",
        "shell",
    }
)

#: The one pinned in-container form a development skill may pre-approve (Q57c, Q58d).
PINNED_EXEC = "scripts/dc exec -T web uv run --no-sync *"

#: `scripts/dc` forms a development skill may pre-approve (Q57c, Q58c). Every other
#: `scripts/dc` rule — unpinned, `run`, `down`, another `exec` — is refused.
DEV_DC_RULES = frozenset(
    {
        PINNED_EXEC,
        "scripts/dc ps *",
        "scripts/dc logs *",
        "scripts/dc up -d *",
        "scripts/dc up -d web",
        "scripts/dc restart *",
        "scripts/dc stop *",
    }
)

#: Operator and `both` skills (Q57d): Read/Grep/Glob, observation, one Write(<dir>/*), and
#: the skill's own vetted wrapper, registered here by name so adding one is a reviewed edit.
OPERATOR_TOOLS = frozenset({"Read", "Grep", "Glob"})
OPERATOR_DC_RULES = frozenset({"scripts/dc ps *", "scripts/dc logs *"})
OPERATOR_WRAPPERS: dict[str, frozenset[str]] = {
    "submit-a-bug": frozenset({"scripts/bug-report *"}),
}

#: Programs whose `<prog> *` rule is arbitrary code or an outward act (Q57b).
_NEVER_PROGRAMS = frozenset(
    {
        "python",
        "python3",
        "scripts/py",
        "uv",
        "docker",
        "scripts/dc",
        "git",
        "gh",
        "curl",
        "wget",
        "gpg",
        "bash",
        "sh",
        "env",
        "sudo",
        "npx",
        "node",
        "eval",
    }
)

#: Rule prefixes never pre-approved in any form (Q57b, Q58e): outward, consent or destructive acts.
_NEVER_PREFIXES = (
    "scripts/*",
    "scripts/dc run",
    "scripts/dc down",
    "docker compose",
    "uv run",
    "git push",
    "git config",
    "git -c",
    "gh api",
    "gh pr",
    "gh release",
    "gh repo create",
    "gh repo delete",
    "gh issue create",
    "gh issue comment",
    "scripts/hooks-install",
    "scripts/promote-to-main.sh",
    "scripts/release-plugin.sh",
    "scripts/spawn-session.sh",
    "scripts/despawn-session.sh",
)

#: Commands Claude Code runs without a prompt; granting them is noise that hides real grants.
READ_ONLY_PROGRAMS = frozenset(
    {
        "ls",
        "cat",
        "head",
        "tail",
        "grep",
        "rg",
        "find",
        "wc",
        "diff",
        "stat",
        "cut",
        "sed",
        "sort",
        "uniq",
        "tr",
        "echo",
        "pwd",
        "cd",
        "tree",
        "file",
        "du",
        "printf",
        "true",
        "test",
        "which",
        "basename",
        "dirname",
        "realpath",
        "readlink",
    }
)
READ_ONLY_GIT = frozenset(
    {"status", "diff", "log", "show", "rev-parse", "branch", "ls-files", "ls-tree", "blame", "merge-base", "describe"}
)

_NAME = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_TOKEN = re.compile(r"[A-Za-z_]+\([^)]*\)|[^\s,]+")
_SOT = re.compile(r"^> \*\*Skill source-of-truth\.\*\*.*?(?=^(?!>))", re.MULTILINE | re.DOTALL)
_SPEC_PATH = re.compile(r"`((?:[a-z_]+/)*specs/spec-[a-z0-9-]+\.md)`")
_HOUSE_CONSTANT = re.compile(r"\b(?:SECRET|TOKEN|PASSWORD|API_KEY)[A-Z0-9_]*\s*[:=]")
_HEDGE = re.compile(r"revoking allow-?list|prompt-skipping hint", re.IGNORECASE)
_FENCE = re.compile(r"^[ \t]*```([^\n`]*)\n(.*?)^[ \t]*```", re.MULTILINE | re.DOTALL)
_SHELL_FENCES = frozenset({"bash", "sh", "shell", "console", "zsh"})
_PROMPTS = re.compile(r"#\s*prompts\b")
_HEREDOC = re.compile(r"<<-?\s*['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?")
_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=\S*$")
_SUBST_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=\$\((.*)\)$", re.DOTALL)
_KEYWORDS = frozenset({"do", "then", "else", "{", "(", "!", "time"})
_SKIP_HEADS = frozenset(
    {"for", "while", "until", "if", "elif", "done", "fi", "esac", "case", "}", ")", "export", "set"}
)
_COUNT_LINE = re.compile(r"TAP ships (\d+) repo skills")


@dataclass
class SkillFindings:
    """One skill's result: hard failures, and the two cross-checks Q57e started as warnings."""

    path: Path
    hard: list[str] = field(default_factory=list)
    warn: list[str] = field(default_factory=list)


def skill_paths(root: Path = REPO_ROOT) -> list[Path]:
    """Every repo skill: `<app>/skills/<name>/SKILL.md` (one level, the wire-skills layout)."""
    # pathlib's `*` matches dot-directories; `.claude/skills/` is the wiring farm, not a home.
    return sorted(p for p in root.glob("*/skills/*/SKILL.md") if not p.relative_to(root).parts[0].startswith("."))


def split_frontmatter(text: str) -> tuple[dict[str, object] | None, str]:
    """(parsed frontmatter or None, body). None means absent or unparseable."""
    if not text.startswith("---\n"):
        return None, text
    end = text.find("\n---\n", 4)
    if end < 0:
        return None, text
    try:
        data = yaml.safe_load(text[4:end])
    except yaml.YAMLError:
        return None, text[end + 5 :]
    return (data if isinstance(data, dict) else None), text[end + 5 :]


def grant_tokens(value: object) -> list[str]:
    """`allowed-tools` as tokens; a space/comma string or a YAML list are both documented."""
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value]
    return _TOKEN.findall(str(value))


def bash_rule(token: str) -> str | None:
    """The command pattern inside `Bash(...)`; '' for bare `Bash`; None for another tool."""
    if token == "Bash":
        return ""
    if token.startswith("Bash(") and token.endswith(")"):
        return token[5:-1].strip()
    return None


def literal_prefix(rule: str) -> str:
    """Everything before the first `*` — the text Claude Code matches literally."""
    return rule.split("*", 1)[0].rstrip()


def _words(command: str) -> list[str]:
    return command.split()


def never_reason(rule: str) -> str | None:
    """Why a Bash rule is on the Q57b never list, or None."""
    if rule in ("", "*"):
        return "bare Bash approves every command"
    words = _words(rule)
    if len(words) == 2 and words[1] == "*" and words[0] in _NEVER_PROGRAMS:
        return f"`{words[0]} *` approves arbitrary code"
    for prefix in _NEVER_PREFIXES:
        if rule == prefix or (not prefix.endswith("*") and rule.startswith(prefix + " ")):
            return f"`{prefix}` is an outward, consent or destructive act that always prompts"
    if rule.startswith("scripts/dc") and rule not in DEV_DC_RULES:
        return (
            "the only `scripts/dc` forms a skill may pre-approve are the pinned exec "
            f"`{PINNED_EXEC}` and `ps`/`logs`/`up -d`/`restart`/`stop`"
        )
    if re.search(r"(^|\s)(-u|--user|--privileged)(\s|$)", rule):
        return "a user switch or privileged flag is never pre-approved"
    return None


def read_only_reason(rule: str) -> str | None:
    """Why a Bash rule grants a read-only built-in (pointless noise), or None."""
    words = _words(literal_prefix(rule))
    if not words:
        return None
    if words[0] in READ_ONLY_PROGRAMS:
        return f"`{words[0]}` already runs without a prompt"
    if words[0] == "git" and len(words) > 1 and words[1] in READ_ONLY_GIT:
        return f"`git {words[1]}` is read-only and already runs without a prompt"
    return None


def _split_parts(line: str) -> list[str]:
    """Split a shell line at unquoted `&&`, `||`, `;`, `|` (Claude Code matches each part)."""
    parts: list[str] = []
    buf: list[str] = []
    quote = ""
    depth = 0
    i = 0
    while i < len(line):
        ch = line[i]
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
            buf.append(ch)
        elif line.startswith("$(", i):
            depth += 1
            buf.append("$(")
            i += 1
        elif ch == ")" and depth:
            depth -= 1
            buf.append(ch)
        elif depth == 0 and (line.startswith("&&", i) or line.startswith("||", i)):
            parts.append("".join(buf))
            buf = []
            i += 1
        elif depth == 0 and ch in ";|&":
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return [p.strip() for p in parts if p.strip()]


def _open_quote(text: str) -> bool:
    """True when `text` ends inside an unclosed single or double quote."""
    quote = ""
    escaped = False
    in_comment = False
    prev = "\n"
    for ch in text:
        if in_comment:
            # An unquoted comment runs to the end of its line; an apostrophe in it opens nothing.
            in_comment = ch != "\n"
        elif escaped:
            escaped = False
        elif ch == "\\" and quote != "'":
            escaped = True
        elif quote:
            if ch == quote:
                quote = ""
        elif ch == "#" and prev.isspace():
            in_comment = True
        elif ch in "'\"":
            quote = ch
        prev = ch
    return bool(quote)


def _strip_comment(line: str) -> str:
    """Drop an unquoted trailing `# comment`."""
    quote = ""
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1].isspace()):
            return line[:i].rstrip()
    return line


def fenced_commands(body: str) -> list[tuple[int, str, bool]]:
    """(line number in body, command part, marked-as-prompting) for each shell-fence command."""
    out: list[tuple[int, str, bool]] = []
    for match in _FENCE.finditer(body):
        info = match.group(1).strip().split()
        if not info or info[0] not in _SHELL_FENCES:
            continue
        fence_prompts = "prompts" in info[1:]
        start = body.count("\n", 0, match.start(2))
        lines = match.group(2).splitlines()
        heredoc_end: str | None = None
        joined = ""
        joined_at = 0
        joined_prompts = False
        for offset, raw in enumerate(lines):
            if heredoc_end is not None:
                if raw.strip() == heredoc_end:
                    heredoc_end = None
                continue
            if not joined:
                joined_at = start + offset + 1
                joined_prompts = False
            joined_prompts = joined_prompts or bool(_PROMPTS.search(raw))
            text = raw.rstrip()
            if text.endswith("\\"):
                joined += text[:-1] + " "
                continue
            joined += text
            if _open_quote(joined):
                # A quoted argument spanning lines (`python -c "…"`) is one command.
                joined += "\n"
                continue
            line, joined = joined.strip(), ""
            if line.startswith("$ "):
                line = line[2:]
            if line.startswith("./"):
                line = line[2:]
            heredoc = _HEREDOC.search(line)
            if heredoc:
                heredoc_end = heredoc.group(1)
            line = _strip_comment(line)
            if not line:
                continue
            parts = _split_parts(line)
            while parts:
                part = parts.pop(0)
                subst = _SUBST_ASSIGN.match(part)
                if subst:
                    # `NAME=$(cmd …)` runs `cmd`; judge what runs, not the assignment.
                    parts = _split_parts(subst.group(1)) + parts
                    continue
                words = part.split()
                while words and words[0] in _KEYWORDS:
                    words = words[1:]
                if not words or words[0] in _SKIP_HEADS or words[0].startswith(("<", ">", "…", "...")):
                    continue
                if all(_ASSIGN.match(w) for w in words):
                    continue
                out.append((joined_at, " ".join(words), fence_prompts or joined_prompts))
    return out


def command_covered(command: str, prefixes: list[str]) -> bool:
    """Granted (literal prefix match on word boundary) or a read-only built-in."""
    for prefix in prefixes:
        if (
            command == prefix
            or command.startswith(prefix + " ")
            or (prefix.endswith("/") and command.startswith(prefix))
        ):
            return True
    words = command.split()
    if words[0] in READ_ONLY_PROGRAMS:
        return True
    return words[0] == "git" and len(words) > 1 and words[1] in READ_ONLY_GIT


def check_skill(path: Path, root: Path = REPO_ROOT) -> SkillFindings:
    """Run every per-skill check over one SKILL.md."""
    found = SkillFindings(path)
    hard = found.hard
    rel = path.relative_to(root).as_posix()
    text = path.read_text(encoding="utf-8")
    front, body = split_frontmatter(text)
    if front is None:
        hard.append("frontmatter is missing or does not parse as a YAML mapping")
        return found

    name = front.get("name")
    if not isinstance(name, str) or name != path.parent.name:
        hard.append(f"`name: {name}` does not match its directory `{path.parent.name}`")
    elif not _NAME.match(name) or len(name) > 64:
        hard.append(f"`name: {name}` is not lowercase letters, digits and single hyphens within 64 chars")
    description = front.get("description")
    if not isinstance(description, str) or not 1 <= len(description) <= 1024:
        hard.append("`description` must be a string of 1-1024 characters")
    unknown = sorted(set(front) - DOCUMENTED_KEYS)
    if unknown:
        hard.append(f"undocumented frontmatter key(s) {unknown} (Claude Code ignores a misspelt key silently)")

    metadata = front.get("metadata")
    audience = metadata.get("tap-audience") if isinstance(metadata, dict) else None
    if audience not in AUDIENCES:
        hard.append(
            f"`metadata.tap-audience` must be one of {list(AUDIENCES)}; found {audience!r} "
            "(owner ruling 2026-12-04, Q57a: required, no default)"
        )

    tokens = grant_tokens(front.get("allowed-tools"))
    rules: list[str] = []
    for token in tokens:
        rule = bash_rule(token)
        if rule is None:
            if audience in ("operator", "both") and token not in OPERATOR_TOOLS:
                if not (token.startswith("Write(") and token.endswith("/*)")):
                    hard.append(f"`{token}` is outside the operator allow-list (Q57d)")
            continue
        rules.append(rule)
        reason = never_reason(rule)
        if reason:
            hard.append(f"`{token}` is on the never list: {reason} (Q57b)")
            continue
        reason = read_only_reason(rule)
        if reason:
            hard.append(f"`{token}` grants a read-only built-in: {reason}")
            continue
        if audience in ("operator", "both"):
            allowed = OPERATOR_DC_RULES | OPERATOR_WRAPPERS.get(path.parent.name, frozenset())
            if rule not in allowed:
                hard.append(f"`{token}` is outside the operator allow-list (Q57d)")
    if audience in ("operator", "both"):
        writes = [t for t in tokens if t.startswith("Write(")]
        if len(writes) > 1:
            hard.append(f"an operator skill may grant one `Write(<dir>/*)`; found {writes} (Q57d)")

    note = _SOT.search(body)
    if note is None:
        hard.append("no `> **Skill source-of-truth.**` note")
    else:
        # The note is a blockquote that may wrap: drop the `>` markers and rejoin before matching.
        block = " ".join(line.lstrip(">").strip() for line in note.group(0).splitlines())
        if f"`{rel}`" not in block:
            hard.append(f"the source-of-truth note does not name the canonical path `{rel}`")
        if "this skill is the bug" not in block:
            hard.append("the source-of-truth note does not say the spec wins (`… this skill is the bug`)")
        specs = _SPEC_PATH.findall(block)
        if not specs:
            hard.append("the source-of-truth note cites no spec (`<app>/specs/spec-*.md` or `specs/spec-*.md`)")
        for spec in specs:
            if not (root / spec).is_file():
                hard.append(f"the source-of-truth note cites `{spec}`, which does not exist")

    for lineno, line in enumerate(text.splitlines(), 1):
        if _HOUSE_CONSTANT.search(line):
            hard.append(f"line {lineno}: a SECRET/TOKEN/PASSWORD/API_KEY-named constant; plant `_LEAK_CANARY`")
        if _HEDGE.search(line):
            hard.append(
                f"line {lineno}: hedges on whether `allowed-tools` restricts; the docs settle it: it "
                "pre-approves and never restricts"
            )

    prefixes = [literal_prefix(r) for r in rules if r]
    for rule in rules:
        prefix = literal_prefix(rule)
        if prefix and prefix not in body:
            found.warn.append(f"`Bash({rule})` is granted but `{prefix}` appears nowhere in the body")
    head = text.count("\n", 0, len(text) - len(body))
    for lineno, command, prompts in fenced_commands(body):
        if prompts or command_covered(command, prefixes):
            continue
        found.warn.append(
            f"line {head + lineno}: `{command[:90]}` is neither granted, a read-only built-in, nor marked `# prompts`"
        )
    return found


def claude_md_findings(root: Path = REPO_ROOT) -> list[str]:
    """CLAUDE.md's Skills table names every skill once, and its count is the number of skills."""
    claude = (root / "CLAUDE.md").read_text(encoding="utf-8")
    section = claude.split("## Skills", 1)[-1].split("\n## ", 1)[0]
    names = [p.parent.name for p in skill_paths(root)]
    problems: list[str] = []
    count = _COUNT_LINE.search(section)
    if count is None:
        problems.append("CLAUDE.md § Skills has no `TAP ships N repo skills` line")
    elif int(count.group(1)) != len(names):
        problems.append(f"CLAUDE.md says {count.group(1)} repo skills; there are {len(names)}")
    table = "\n".join(line for line in section.splitlines() if line.startswith("|"))
    for name in names:
        if f"`{name}`" not in table:
            problems.append(f"CLAUDE.md § Skills table has no row naming `{name}`")
    return problems


class SkillConformanceGuard(Guard):
    slug = "skill-conformance"
    map_row = "Repo skill grants and shape"
    rid = RID
    description = (
        "A repo skill's allowed-tools is a pre-approval Claude Code applies before anyone reads the body, "
        "even in an untrusted -p run, and a Bash rule is a prefix text match. An unpinned `scripts/dc *` or "
        "`git *` grant is arbitrary code on the developer's machine; an unmarked audience lets an operator "
        "skill carry development grants; a stale CLAUDE.md row hides a skill. Owner rulings 2026-12-04 Q57/Q58."
    )

    def check(self) -> None:
        """TAP-IMPLEMENTS: req-dev-localexec-skill-grants@f0f7c1f977be/de701dce2b25 (enforcement) — the one
        build-time assertion that every repo skill carries its audience marker, grants nothing on the never
        list or outside its audience's allow-list, cites a spec that resolves, and is listed in CLAUDE.md.
        """
        failures = claude_md_findings()
        for path in skill_paths():
            found = check_skill(path)
            rel = path.relative_to(REPO_ROOT).as_posix()
            failures += [f"{rel}: {msg}" for msg in found.hard]
            if WARN_CHECKS_ENFORCED:
                failures += [f"{rel}: {msg}" for msg in found.warn]
        if failures:
            raise AssertionError(
                "Repo skill conformance (create-skill / verify-skill; owner rulings 2026-12-04 Q57/Q58):\n  - "
                + "\n  - ".join(failures)
            )
