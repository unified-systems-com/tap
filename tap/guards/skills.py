"""Repo-skill conformance guard — `spec-dev-local-execution.md` (`req-dev-localexec-skill-grants`).

A repo skill is local execution twice over: its body is text an agent obeys, and its
frontmatter `allowed-tools` is a grant Claude Code acts on before anyone reads the body. The
Claude Code docs settle what that grant is: it **pre-approves** and never restricts, it lasts
the invoking turn, and a project skill's grant applies even in a `-p` run in a folder nobody
trusted. A Bash rule is a prefix text match, so `Bash(scripts/dc *)` approves anything
`docker compose` can do, `exec` of any program and `run -v /:/host` included.

This guard holds every `*/skills/*/SKILL.md` to the owner-ruled policy (owner rulings
2026-12-04, Q57a–e and Q58a–g): an audience marker; a POSITIVE allow-list per audience, so a
grant is refused unless it is listed, whatever its spelling; a never list matched on the program
token in any argument or wildcard shape, for a clear message; no grants of read-only built-ins;
no execution-bearing frontmatter; a source-of-truth note whose spec resolves; the CLAUDE.md
table and count; the house identifier-naming rule; and no hedge about whether `allowed-tools`
restricts. The procedure behind it, with the judgement checks a scan cannot make, is the
`create-skill` / `verify-skill` pair under `tap/skills/`.

Two checks started as warnings because existing skills carried a backlog (Q57e): every granted
Bash rule is used in the body, and every command in a ` ```bash ` fence is granted, a read-only
built-in, or marked as prompting. `WARN_CHECKS_ENFORCED` flips them to hard failures once the
backlog is drained; the backlog was drained in the change that introduced the guard.

Raises explicitly rather than asserting: a bare ``assert`` vanishes under ``python -O``.
"""

from __future__ import annotations

import posixpath
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from tap.guards.base import REPO_ROOT, Guard

RID = "req-dev-localexec-skill-grants"

#: Q57e: the two body/grant cross-checks hard-fail once the backlog is drained (it is).
WARN_CHECKS_ENFORCED = True

AUDIENCES = ("development", "operator", "both")

#: Frontmatter keys the Claude Code skills reference and the Agent Skills spec document, and that
#: carry no execution of their own. Claude Code ignores a misspelt key silently, so an unknown key
#: is a defect.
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
        "paths",
    }
)

#: Documented keys that make a skill run something besides its `allowed-tools`: `hooks` (shell
#: commands on the skill's lifecycle), `shell` (the shell for `!`-command preprocessing) and
#: `agent` (a subagent with its own tool set). None is in use; one arrives through a reviewed
#: change to this guard, not through a skill edit.
EXECUTION_KEYS = frozenset({"hooks", "shell", "agent"})

#: `!`command`` in a skill body runs at load time, before the model reads the skill.
_PREPROCESS = re.compile(r"(?:^|\s)!`")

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

#: Local git verbs a development skill may pre-approve when it commits (Q57c).
DEV_GIT_RULES = frozenset({"git add *", "git commit *", "git switch -c *"})

#: Non-Bash tools a development skill may pre-approve: reading, `Write`/`Edit` (Q57c), WebSearch
#: (Q58f), and the orchestration tools that run nothing themselves. WebFetch always prompts.
DEV_TOOLS = frozenset({"Read", "Grep", "Glob", "Write", "Edit", "WebSearch", "Task", "Skill", "AskUserQuestion"})

#: Named per-skill additions an owner ruling made, by skill: Q58a gives `get-started` host
#: preparation. Adding one is a reviewed edit here and in the spec.
DEV_SKILL_RULES: dict[str, frozenset[str]] = {
    "get-started": frozenset({"uname *", "mkdir *"}),
}

#: The reviewed development entry points under `scripts/`, each with the argument shapes a skill
#: may pre-approve ("*" = any arguments, "" = the bare command, "probe" = exactly that subcommand,
#: "drive *" = that subcommand with any arguments). A script, or a subcommand, not listed here
#: prompts. Each was read before it was listed: none pushes, opens a PR, releases, spawns, or takes a
#: consent. Two read from the network, and each is the gate on that read: `bug-fix-intake` (one
#: GitHub issue, author-gated, read as data) and `verify-openssl-release` (public OpenSSL release
#: metadata and signatures; it edits nothing). `drive-browser install` downloads code and is left out.
DEV_SCRIPT_RULES: dict[str, frozenset[str]] = {
    "scripts/bug-fix-intake": frozenset({"*"}),
    "scripts/change-tier": frozenset({"*"}),
    "scripts/check-dco": frozenset({"*"}),
    "scripts/check-issue-link": frozenset({"*"}),
    "scripts/check-rids": frozenset({"*"}),
    "scripts/code-profile": frozenset({"*"}),
    "scripts/drive-browser": frozenset({"probe", "drive *", "fetch *", "graph-nodes *"}),
    "scripts/gryphon-coverage-ratchet": frozenset({"*"}),
    "scripts/gryphon-findings": frozenset({"*"}),
    "scripts/gryphon-fuzz-campaign": frozenset({"*"}),
    "scripts/implements-tag": frozenset({"*"}),
    "scripts/log-site-id": frozenset({"*"}),
    "scripts/pr-via": frozenset({"*"}),
    "scripts/pytest-serial": frozenset({"*"}),
    "scripts/test": frozenset({"*"}),
    "scripts/uuid7": frozenset({"*"}),
    "scripts/verify-openssl-release": frozenset({"*"}),
}

#: Operator and `both` skills (Q57d): Read/Grep/Glob, observation, one Write(<dir>/*), and
#: the skill's own vetted wrapper, registered here by name so adding one is a reviewed edit.
OPERATOR_TOOLS = frozenset({"Read", "Grep", "Glob"})
OPERATOR_DC_RULES = frozenset({"scripts/dc ps *", "scripts/dc logs *"})
#: A wrapper is registered by subcommand, so a verb that acts outward (`send`) or takes the
#: reporter's typed consent (`consent`) is left out and prompts; `search` and `issue` read GitHub
#: only through the wrapper's own gates (our repositories, read as data).
OPERATOR_WRAPPERS: dict[str, frozenset[str]] = {
    "submit-a-bug": frozenset(
        f"scripts/bug-report {verb} *"
        for verb in ("route", "component", "observe", "render", "check", "preview", "search", "issue", "finish")
    ),
}
#: The one directory each operator skill may write into, registered by name like the wrappers.
OPERATOR_WRITE_DIRS: dict[str, str] = {
    "submit-a-bug": ".bug-reports",
}
#: Directories no grant may write into, whatever the registry says: they execute or configure.
_UNWRITABLE_DIRS = frozenset({".githooks", ".claude", ".github", "scripts", ".git", "docker"})

#: Programs that are arbitrary code, a runner for another command, or an outward act (Q57b),
#: matched on the program token whatever follows it. `git` passes only as `DEV_GIT_RULES`.
_NEVER_PROGRAMS = frozenset(
    {
        "scripts/py",
        "uv",
        "uvx",
        "docker",
        "docker-compose",
        "podman",
        "kubectl",
        "git",
        "gh",
        "curl",
        "wget",
        "gpg",
        "ssh",
        "scp",
        "rsync",
        "nc",
        "bash",
        "sh",
        "zsh",
        "dash",
        "fish",
        "env",
        "sudo",
        "doas",
        "nohup",
        "xargs",
        "exec",
        "command",
        "nice",
        "time",
        "timeout",
        "watch",
        "eval",
        "source",
        ".",
        "npx",
        "node",
        "npm",
        "perl",
        "ruby",
    }
)
_NEVER_PROGRAM_PATTERN = re.compile(r"^(?:python|pip)[0-9.]*$")

#: Repo scripts that are consent gates or outward/destructive acts: they always prompt (Q57b).
_NEVER_SCRIPTS = frozenset(
    {
        "scripts/hooks-install",
        "scripts/promote-to-main.sh",
        "scripts/promote-all-sessions.sh",
        "scripts/promote-lite-session.sh",
        "scripts/release-plugin.sh",
        "scripts/spawn-session.sh",
        "scripts/lite-spawn.sh",
        "scripts/despawn-session.sh",
    }
)

#: Commands Claude Code runs without a prompt; granting them is noise that hides real grants. A
#: command from this set still counts as a write when it redirects output to a file or takes a
#: writing flag (`_writes`).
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
        "[",
        "[[",
        "which",
        "basename",
        "dirname",
        "realpath",
        "readlink",
    }
)
READ_ONLY_GIT = frozenset({"status", "diff", "log", "show", "rev-parse", "ls-files", "ls-tree", "blame", "merge-base"})
_FIND_WRITES = frozenset({"-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprint0", "-fprintf", "-fls"})

# No nested quantifiers anywhere below: a skill is untrusted text, and `(x+)*` shapes backtrack.
_NAME_PART = re.compile(r"[a-z0-9]+")
_GRANT_ENTRY = re.compile(r"[A-Za-z_]+\([^)]*\)|[^\s,]+")
_SOT_HEAD = "> **Skill source-of-truth.**"
_SPEC_PATH = re.compile(r"`([a-z_/]*specs/spec-[a-z0-9-]+\.md)`")
_HOUSE_IDENTIFIER = re.compile(r"\b(?:SECRET|TOKEN|PASSWORD|API_KEY)[A-Z0-9_]*\s*[:=]")
_HEDGE = re.compile(r"revoking allow-?list|prompt-skipping hint", re.IGNORECASE)
_SHELL_FENCES = frozenset({"bash", "sh", "shell", "console", "zsh"})
_PROMPTS = re.compile(r"#\s*prompts\b")
_HEREDOC = re.compile(r"<<-?\s*['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?")
_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=\S*$")
_SUBST_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=\$\((.*)\)$", re.DOTALL)
_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"")
_PLACEHOLDER = re.compile(r"<[^<>\n]*>")
_REDIRECT = re.compile(r"&?[0-9]?>>?[ \t]*([^ \t]*)")
_KEYWORDS = frozenset({"do", "then", "else", "if", "elif", "while", "until", "!", "{", "("})
_SKIP_HEADS = frozenset({"for", "done", "fi", "esac", "case", "}", ")", "set", "local", "readonly"})
_COUNT_LINE = re.compile(r"TAP ships (\d+) repo skills")
_COMMITTED_LINK = re.compile(r"!\.claude/skills/([a-z0-9-]+)")


def committed_skills(root: Path = REPO_ROOT) -> frozenset[str]:
    """Skills whose `.claude/skills/` link is committed: the `.gitignore` re-includes (today `get-started`).

    Read from `.gitignore` rather than git, so the answer is the same in a container with no usable git.
    """
    gitignore = root / ".gitignore"
    if not gitignore.is_file():
        return frozenset()
    lines = gitignore.read_text(encoding="utf-8").splitlines()
    return frozenset(m.group(1) for line in lines if (m := _COMMITTED_LINK.fullmatch(line.strip())))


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


def grant_entries(value: object) -> list[str]:
    """`allowed-tools` as entries; a space/comma string or a YAML list are both documented."""
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value]
    return _GRANT_ENTRY.findall(str(value))


def bash_rule(entry: str) -> str | None:
    """The normalised command pattern inside `Bash(...)`; '' for bare `Bash`; None for another tool."""
    if entry == "Bash":
        return ""
    if entry.startswith("Bash(") and entry.endswith(")"):
        return normalise_rule(entry[5:-1])
    return None


def normalise_rule(rule: str) -> str:
    """One spelling per rule: the legacy `cmd:*` form becomes `cmd *`, and whitespace collapses."""
    rule = " ".join(rule.split())
    if rule.endswith(":*"):
        rule = rule[:-2].rstrip() + " *"
    return rule


def literal_prefix(rule: str) -> str:
    """Everything before the first `*` — the text Claude Code matches literally."""
    return rule.split("*", 1)[0].rstrip()


def _canonical_path(word: str) -> str | None:
    """`word` when it is a path already in canonical form, else None.

    The shell and `Path.is_file()` both resolve `.`, `..` and `//`, so `scripts/./py`,
    `scripts/uuid7/../dc` and `scripts/../scripts/hooks-install` run the real program while
    reading as another name. A grant must spell its program the one canonical way.
    """
    if word.endswith("/") or "//" in word:
        return None
    return word if posixpath.normpath(word) == word else None


def program_of(rule: str) -> str:
    """The program a rule or command runs: its first word, by basename unless it is a repo script."""
    words = rule.split()
    if not words:
        return ""
    first = words[0]
    if "/" in first and not first.startswith("scripts/"):
        first = first.rsplit("/", 1)[-1]
    return first


def never_reason(rule: str) -> str | None:
    """Why a Bash rule is on the Q57b never list, whatever its arguments or wildcard style, or None."""
    if rule in ("", "*"):
        return "bare Bash approves every command"
    first = rule.split()[0]
    if "/" in first and _canonical_path(first) is None:
        return (
            f"`{first}` is not a canonical path (`.`, `..`, `//` or a trailing `/`); a spelling that resolves to "
            "another program would defeat every name check, so it is refused"
        )
    program = program_of(rule)
    if program.startswith("*") or program == "scripts/*" or program.endswith("/*"):
        return "a wildcard program approves every command it matches"
    # Checked by basename too, so an absolute or nested path to a never-listed script still matches.
    if program.startswith("scripts/") or "/" in first:
        script = "scripts/" + posixpath.basename(first)
        if script in _NEVER_SCRIPTS or (script in ("scripts/py", "scripts/dc") and program != "scripts/dc"):
            return f"`{first}` names `{script}`, which always prompts"
    if program == "scripts/dc":
        if rule in DEV_DC_RULES:
            return None
        return (
            "the only `scripts/dc` forms a skill may pre-approve are the pinned exec "
            f"`{PINNED_EXEC}` and `ps`/`logs`/`up -d`/`restart`/`stop`"
        )
    if program == "git" and rule in DEV_GIT_RULES:
        return None
    if program in _NEVER_PROGRAMS or _NEVER_PROGRAM_PATTERN.match(program):
        return f"`{program}` runs arbitrary code or reaches outward, in any argument shape"
    if program in _NEVER_SCRIPTS:
        return f"`{program}` is a consent gate or an outward or destructive act, and always prompts"
    if re.search(r"(^|\s)(-u|--user|--privileged)(\s|$)", rule):
        return "a user switch or privileged flag is never pre-approved"
    return None


def read_only_reason(rule: str) -> str | None:
    """Why a Bash rule grants a read-only built-in (pointless noise), or None."""
    words = literal_prefix(rule).split()
    if not words:
        return None
    if words[0] in READ_ONLY_PROGRAMS:
        return f"`{words[0]}` already runs without a prompt"
    if words[0] == "git" and len(words) > 1 and words[1] in READ_ONLY_GIT:
        return f"`git {words[1]}` is read-only and already runs without a prompt"
    return None


def _names_repo_script(rule: str) -> bool:
    """True when a rule's program is a path into a `scripts/` directory, however it is spelt.

    `scripts/dc`, `./scripts/dc`, `/abs/clone/scripts/dc` and `tools/../scripts/dc` all run a file
    the checkout supplies; a committed skill may grant none of them (req-dev-localexec-skill-grants-10).
    """
    words = rule.split()
    if not words:
        return False
    first = words[0]
    return first.startswith(("scripts/", "./scripts/", "scripts*")) or "/scripts/" in first or first == "scripts"


def _repo_script_rule(rule: str, root: Path) -> bool:
    """A registered script entry point in a registered argument shape, at a canonical, unlinked path."""
    program = rule.split()[0]
    shapes = DEV_SCRIPT_RULES.get(program, frozenset())
    if not any(rule == (f"{program} {shape}" if shape else program) for shape in shapes):
        return False
    if (
        _canonical_path(program) is None
        or not program.startswith("scripts/")
        or "*" in program
        or program in _NEVER_SCRIPTS
        or program in ("scripts/dc", "scripts/py")
    ):
        return False
    path = root / program
    scripts_dir = (root / "scripts").resolve()
    # A symlink could name one script and run another; the resolved file must sit inside scripts/.
    return (
        path.is_file()
        and not any(p.is_symlink() for p in (path, *path.parents) if p.is_relative_to(root) and p != root)
        and path.resolve().is_relative_to(scripts_dir)
    )


def allowed_reason(rule: str, audience: object, skill: str, root: Path) -> str | None:
    """Why a (never-list-clean) Bash rule is outside its audience's allow-list, or None."""
    if audience in ("operator", "both"):
        if rule in OPERATOR_DC_RULES or rule in OPERATOR_WRAPPERS.get(skill, frozenset()):
            return None
        return "outside the operator allow-list (Q57d)"
    if (
        rule in DEV_DC_RULES
        or rule in DEV_GIT_RULES
        or rule in DEV_SKILL_RULES.get(skill, frozenset())
        or _repo_script_rule(rule, root)
    ):
        return None
    return (
        "outside the development allow-list (Q57c): the pinned exec, `scripts/dc` ps/logs/up -d/"
        "restart/stop, a reviewed script in a shape registered in `DEV_SCRIPT_RULES`, or local "
        "`git add`/`commit`/`switch -c`"
    )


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
        elif depth == 0 and ch in ";|" or (depth == 0 and ch == "&" and not line.startswith("&>", i)):
            if ch == "&" and i and line[i - 1] in "<>":
                buf.append(ch)
            else:
                parts.append("".join(buf))
                buf = []
        else:
            buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return [p.strip() for p in parts if p.strip()]


def _substitutions(text: str) -> list[str]:
    """The commands inside every `$(…)` (outermost first) and backtick pair in `text`."""
    found: list[str] = []
    i = 0
    while i < len(text):
        if text.startswith("$(", i):
            depth, j = 1, i + 2
            while j < len(text) and depth:
                if text.startswith("$(", j):
                    depth += 1
                    j += 1
                elif text[j] == ")":
                    depth -= 1
                j += 1
            inner = text[i + 2 : j - 1]
            found.append(inner)
            found.extend(_substitutions(inner))
            i = j
        elif text[i] == "`":
            end = text.find("`", i + 1)
            if end < 0:
                break
            found.append(text[i + 1 : end])
            i = end + 1
        else:
            i += 1
    return found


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


def _commands_in(part: str) -> list[str]:
    """The commands one split part runs: itself (keywords stripped) and its substitutions."""
    out: list[str] = []
    for inner in _substitutions(part):
        for sub in _split_parts(inner):
            out.extend(_commands_in(sub))
    subst = _SUBST_ASSIGN.match(part)
    if subst:
        # `NAME=$(cmd …)` runs `cmd`, already collected above; the assignment runs nothing.
        return out
    words = part.split()
    while words and words[0] in _KEYWORDS:
        words = words[1:]
    if words and words[0] == "export":
        words = words[1:]
    if not words or words[0] in _SKIP_HEADS or words[0].startswith(("<", ">", "…", "...")):
        return out
    if all(_ASSIGN.match(w) for w in words):
        return out
    return [" ".join(words), *out]


def fenced_commands(body: str) -> list[tuple[int, str, bool]]:
    """(line number in body, command, marked-as-prompting) for each command in a shell fence."""
    out: list[tuple[int, str, bool]] = []
    lines = body.split("\n")
    i = 0
    while i < len(lines):
        opener = lines[i].strip()
        if not opener.startswith("```"):
            i += 1
            continue
        info = opener[3:].split()
        end = i + 1
        while end < len(lines) and not lines[end].strip().startswith("```"):
            end += 1
        if info and info[0] in _SHELL_FENCES:
            out.extend(_fence_commands(lines[i + 1 : end], i + 1, "prompts" in info[1:]))
        i = end + 1
    return out


def _fence_commands(lines: list[str], start: int, fence_prompts: bool) -> list[tuple[int, str, bool]]:
    out: list[tuple[int, str, bool]] = []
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
        heredoc = _HEREDOC.search(line)
        if heredoc:
            heredoc_end = heredoc.group(1)
        line = _strip_comment(line)
        for part in _split_parts(line) if line else []:
            for command in _commands_in(part):
                if command.startswith("./"):
                    command = command[2:]
                out.append((joined_at, command, fence_prompts or joined_prompts))
    return out


#: sed commands that neither write a file nor run one: everything but `w`/`W` (write), `e` (execute)
#: and GNU's `s///w`/`s///e` flags, which `_sed_script_writes` handles on their own.
_SED_SAFE_COMMANDS = frozenset("pdDnNgGhHxlqQ=PzF{}!")
_SED_LABEL_COMMANDS = frozenset("btT:")
_SED_TEXT_COMMANDS = frozenset("aicrR")
#: sed options that take no argument and write nothing. Anything else (`-i`, `-f`, `--file`, an option
#: this list does not know) makes the invocation a write unless proved otherwise.
_SED_READ_FLAGS = frozenset({"-n", "-E", "-r", "-s", "-z", "-u", "--quiet", "--silent", "--posix", "--debug"})
_SED_READ_FLAG_LONG = frozenset({"--regexp-extended", "--separate", "--null-data", "--unbuffered", "--sandbox"})


def _sed_skip_delimited(script: str, i: int, delim: str) -> int:
    """Index just past the next unescaped `delim` at or after `i`; len(script) when there is none."""
    while i < len(script):
        ch = script[i]
        if ch == "\\":
            i += 2
            continue
        if ch == delim:
            return i + 1
        i += 1
    return len(script)


def _sed_skip_address(script: str, i: int) -> int:
    """Index past one sed address (`12`, `$`, `/re/I`, `\\cREc`, `first~step`), or `i` if none."""
    if i < len(script) and script[i] == "/":
        i = _sed_skip_delimited(script, i + 1, "/")
    elif i + 1 < len(script) and script[i] == "\\":
        i = _sed_skip_delimited(script, i + 2, script[i + 1])
    else:
        while i < len(script) and (script[i].isdigit() or script[i] in "$~+"):
            i += 1
        return i
    while i < len(script) and script[i] in "IM":
        i += 1
    return i


def _sed_script_writes(script: str) -> bool:
    """True unless every command in a sed script provably neither writes a file nor runs a command.

    Writes are `w`/`W file` and the `s///w file` flag; GNU's `e` command and `s///e` flag execute.
    A command this scanner does not know counts as a write: it is a reviewer's to read.
    """
    i = 0
    n = len(script)
    while i < n:
        while i < n and (script[i].isspace() or script[i] == ";"):
            i += 1
        if i >= n:
            return False
        i = _sed_skip_address(script, i)
        if i < n and script[i] == ",":
            i = _sed_skip_address(script, i + 1)
        while i < n and script[i] in " \t!":
            i += 1
        if i >= n:
            return False
        cmd = script[i]
        i += 1
        if cmd in "wWe":
            return True
        if cmd == "s" or cmd == "y":
            if i >= n or script[i] in "\n\\":
                return True
            delim = script[i]
            i = _sed_skip_delimited(script, i + 1, delim)
            i = _sed_skip_delimited(script, i, delim)
            if cmd == "s":
                start = i
                while i < n and script[i] not in ";\n}":
                    i += 1
                if any(flag in "we" for flag in script[start:i]):
                    return True
            continue
        if cmd in _SED_LABEL_COMMANDS:
            while i < n and script[i] not in ";\n":
                i += 1
            continue
        if cmd in _SED_TEXT_COMMANDS:
            # `a text`, `r file`: the rest of the line is the argument, and none of them writes.
            while i < n and script[i] != "\n":
                i += 1
            continue
        if cmd not in _SED_SAFE_COMMANDS:
            return True
    return False


def _sed_writes(command: str) -> bool:
    """A `sed` invocation that writes or executes: `-i`, a `-f` script it cannot read, `w`/`W`/`e`."""
    try:
        words = shlex.split(command)
    except ValueError:
        return True
    scripts: list[str] = []
    args = words[1:]
    i = 0
    operands: list[str] = []
    while i < len(args):
        arg = args[i]
        if arg == "--":
            operands.extend(args[i + 1 :])
            break
        if arg in ("-e", "--expression"):
            if i + 1 >= len(args):
                return True
            scripts.append(args[i + 1])
            i += 2
            continue
        if arg.startswith("--expression="):
            scripts.append(arg.split("=", 1)[1])
        elif arg.startswith("-e") and not arg.startswith("--"):
            scripts.append(arg[2:])
        elif arg.startswith("-") and arg != "-":
            if arg in _SED_READ_FLAGS or arg.split("=", 1)[0] in _SED_READ_FLAG_LONG:
                pass
            elif arg.startswith("-l") or arg.startswith("--line-length"):
                if arg in ("-l", "--line-length"):
                    i += 1
            elif not arg.startswith("--") and all(f"-{c}" in _SED_READ_FLAGS for c in arg[1:]):
                pass  # combined short flags, e.g. `-nE`
            else:
                return True  # -i, -f/--file (a script the scan cannot see), or an unknown option
        else:
            operands.append(arg)
        i += 1
    if not scripts:
        if not operands:
            return True
        scripts.append(operands[0])
    return any(_sed_script_writes(script) for script in scripts)


def _writes(command: str) -> bool:
    """A command that writes: an output redirection to a file, or a writing flag of a read-only tool."""
    # Quoted text and `<placeholder>`s carry no redirection (`--boot-dir <worktree>/boot`).
    unquoted = _PLACEHOLDER.sub("x", _QUOTED.sub("''", command))
    for match in _REDIRECT.finditer(unquoted):
        target = match.group(1)
        if target and not target.startswith("&") and target != "/dev/null":
            return True
    words = unquoted.split()
    program = words[0]
    args = words[1:]
    if program == "sed":
        # Read the quoted program too: `sed 's/a/b/w out'` and `sed '1w out'` write without `-i`.
        return _sed_writes(command)
    if program == "find" and any(a in _FIND_WRITES for a in args):
        return True
    if program in ("sort", "tree") and any(a == "-o" or a.startswith("--output") for a in args):
        return True
    return program == "git" and any(a.startswith("--output") for a in args)


def is_read_only(command: str) -> bool:
    """A command Claude Code runs without a prompt: a read-only built-in that writes nothing."""
    words = command.split()
    if not words or _writes(command):
        return False
    if words[0] in READ_ONLY_PROGRAMS:
        return True
    return words[0] == "git" and len(words) > 1 and words[1] in READ_ONLY_GIT


def rule_covers(rule: str, command: str) -> bool:
    """Claude Code's match: `prefix *` is the prefix alone or with arguments; a rule with no `*` is exact."""
    if rule.endswith(" *"):
        prefix = rule[:-2]
        return command == prefix or command.startswith(prefix + " ")
    if "*" in rule:
        return command.startswith(literal_prefix(rule))
    return command == rule


def command_covered(command: str, rules: list[str]) -> bool:
    """Granted by one of `rules`, or a read-only built-in."""
    return any(rule_covers(rule, command) for rule in rules if rule) or is_read_only(command)


def _source_of_truth_note(body: str) -> str | None:
    """The `> **Skill source-of-truth.**` blockquote paragraph, its `>` markers dropped, or None."""
    lines = body.split("\n")
    for i, line in enumerate(lines):
        if line.startswith(_SOT_HEAD):
            block = []
            for follow in lines[i:]:
                if not follow.startswith(">"):
                    break
                block.append(follow.lstrip(">").strip())
            return " ".join(block)
    return None


def write_dir_reason(entry: str, skill: str) -> str | None:
    """Why an operator `Write(<dir>/*)` grant is refused, or None for the skill's registered directory."""
    if not (entry.startswith("Write(") and entry.endswith("/*)")):
        return "is not the `Write(<dir>/*)` shape"
    directory = entry[len("Write(") : -len("/*)")]
    if not directory or directory.startswith(("/", "~")) or _canonical_path(directory) is None or ".." in directory:
        return "names a directory that is not a plain relative path inside the repository"
    if directory.split("/")[0] in _UNWRITABLE_DIRS:
        return f"writes into `{directory}`, which executes or configures this repository"
    if OPERATOR_WRITE_DIRS.get(skill) != directory:
        return f"writes into `{directory}`, which is not this skill's registered directory (`OPERATOR_WRITE_DIRS`)"
    return None


def _check_grants(
    found: SkillFindings, front: dict[str, object], audience: object, skill: str, root: Path
) -> list[str]:
    """Every `allowed-tools` entry against the never list, the read-only rule and the allow-list."""
    hard = found.hard
    entries = grant_entries(front.get("allowed-tools"))
    rules: list[str] = []
    operator = audience in ("operator", "both")
    for entry in entries:
        rule = bash_rule(entry)
        if rule is None:
            if operator:
                if entry.startswith("Write("):
                    reason = write_dir_reason(entry, skill)
                    if reason:
                        hard.append(f"`{entry}` {reason} (Q57d)")
                elif entry not in OPERATOR_TOOLS:
                    hard.append(f"`{entry}` is outside the operator allow-list (Q57d)")
            elif entry not in DEV_TOOLS:
                hard.append(f"`{entry}` is outside the development allow-list (Q57c); it prompts")
            continue
        rules.append(rule)
        reason = read_only_reason(rule)
        if reason:
            hard.append(f"`{entry}` grants a read-only built-in: {reason}")
            continue
        reason = never_reason(rule)
        if reason:
            hard.append(f"`{entry}` is on the never list: {reason} (Q57b)")
            continue
        reason = allowed_reason(rule, audience, skill, root)
        if reason:
            hard.append(f"`{entry}` is {reason}")
    if operator:
        writes = [e for e in entries if e.startswith("Write(")]
        if len(writes) > 1:
            hard.append(f"an operator skill may grant one `Write(<dir>/*)`; found {writes} (Q57d)")
    return rules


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
    elif len(name) > 64 or not all(_NAME_PART.fullmatch(part) for part in name.split("-")):
        hard.append(f"`name: {name}` is not lowercase letters, digits and single hyphens within 64 chars")
    description = front.get("description")
    if not isinstance(description, str) or not 1 <= len(description) <= 1024:
        hard.append("`description` must be a string of 1-1024 characters")
    executing = sorted(set(front) & EXECUTION_KEYS)
    if executing:
        hard.append(f"execution-bearing frontmatter {executing} runs outside `allowed-tools`; it is refused")
    unknown = sorted(set(front) - DOCUMENTED_KEYS - EXECUTION_KEYS)
    if unknown:
        hard.append(f"undocumented frontmatter key(s) {unknown} (Claude Code ignores a misspelt key silently)")

    metadata = front.get("metadata")
    audience = metadata.get("tap-audience") if isinstance(metadata, dict) else None
    if audience not in AUDIENCES:
        hard.append(
            f"`metadata.tap-audience` must be one of {list(AUDIENCES)}; found {audience!r} "
            "(owner ruling 2026-12-04, Q57a: required, no default)"
        )

    rules = _check_grants(found, front, audience, path.parent.name, root)
    if path.parent.name in committed_skills(root):
        # A committed skill's grant applies to anyone who clones, even in an untrusted `-p` run. Any
        # `scripts/` path runs that checkout's own copy of the script, which the clone controls, so a
        # committed skill pre-approves no repo script at all (owner rulings 2026-12-05: Q63a for
        # `scripts/dc up`, widened to every `scripts/` path in the r112 mop-up).
        for rule in rules:
            if _names_repo_script(rule):
                hard.append(
                    f"`Bash({rule})` pre-approves a repo script from a committed skill; an untrusted clone "
                    "controls that script, so it must prompt (Q63a)"
                )

    block = _source_of_truth_note(body)
    if block is None:
        hard.append(f"no `{_SOT_HEAD}` note")
    else:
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
        if _HOUSE_IDENTIFIER.search(line):
            hard.append(f"line {lineno}: a SECRET/TOKEN/PASSWORD/API_KEY-named identifier; plant `_LEAK_CANARY`")
        if _HEDGE.search(line):
            hard.append(
                f"line {lineno}: hedges on whether `allowed-tools` restricts; the docs settle it: it "
                "pre-approves and never restricts"
            )
        if _PREPROCESS.search(line):
            hard.append(f"line {lineno}: `!`-command preprocessing runs before the model reads the skill; refused")

    for rule in rules:
        used = literal_prefix(rule) if "*" in rule else rule
        if used and used not in body:
            found.warn.append(f"`Bash({rule})` is granted but `{used}` appears nowhere in the body")
    head = text.count("\n", 0, len(text) - len(body))
    for lineno, command, prompts in fenced_commands(body):
        if prompts or command_covered(command, rules):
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
        """TAP-IMPLEMENTS: req-dev-localexec-skill-grants@bf5f9eeadc5c/de701dce2b25 (enforcement) — the one
        build-time assertion that every repo skill carries its audience marker, grants nothing on the never
        list or outside its audience's allow-list, runs nothing outside its grant, cites a spec that
        resolves, and is listed in CLAUDE.md.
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
