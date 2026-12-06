---
name: verify-skill
description: Check one TAP repo skill, or all of them, against the create-skill standard — frontmatter valid, tap-audience marker present, allowed-tools within the audience rule, every granted command used and every fenced command either granted or marked as prompting, description pattern, source-of-truth note and spec, CLAUDE.md row and count, and the house naming rules in examples. Reports pass/fail per check with file:line; changes nothing. Use after create-skill, after editing any SKILL.md frontmatter, and before a PR that touches `*/skills/`. NOT for writing or fixing a skill (that is create-skill), and NOT a substitute for the skill-conformance guard on the mechanical checks.
allowed-tools: Read Grep Glob
argument-hint: "[skill-name | all]"
metadata:
  tap-audience: development
---

# Verify a TAP skill

> **Skill source-of-truth.** Canonical location: `tap/skills/verify-skill/SKILL.md`. `.claude/skills/verify-skill` is
> a wiring symlink (`scripts/wire-skills.sh`). Edit the canonical. The standard it checks is
> `tap/skills/create-skill/SKILL.md`; the canon behind both is `specs/spec-dev-local-execution.md`
> (`req-dev-localexec-skill-grants`). Where this skill and the spec disagree, the spec wins and this skill is the bug.

This skill pre-approves nothing beyond `Read Grep Glob`, and needs nothing more: every check is a read. It reports; it
never edits a skill, and a failure is fixed through create-skill.

## Best practices for TAP

The shared list is [AGENTS.md § Best practices for TAP](../../../AGENTS.md#best-practices-for-tap). For this skill, lead with:

- **Name the evidence behind every claim** (12): each verdict carries the file:line it rests on.
- **Treat specs as canon** (13): a skill whose cited spec does not resolve fails, whatever else it gets right.

## Scope

`<name>` checks `*/skills/<name>/SKILL.md`; `all` (default) globs `*/skills/*/SKILL.md`. Report one block per skill and
a summary line: skills checked, checks failed, and which checks need a human verdict.

## The checks

Each check is marked **G** (the `skill-conformance` guard enforces it in CI: `tap/guards/skills.py`), **M**
(mechanical, not yet in the guard) or **J** (judgement: this skill only).

| # | Check | How | |
| --- | --- | --- | --- |
| 1 | Frontmatter parses as YAML; `name` matches the dir, `[a-z0-9-]`, no `--`, at most 64; `description` 1–1024 chars | read the YAML block | G |
| 2 | Only documented keys at top level (no misspelt `allowed_tools`, no top-level `tap-audience`), none execution-bearing (`hooks`, `shell`, `agent`), and no `!`-command preprocessing in the body | compare to create-skill Step 4 | G |
| 3 | `metadata.tap-audience` ∈ {development, operator, both} | read `metadata` | G |
| 4 | No grant on the never list, matched on the program in any argument or wildcard shape (`cmd *`, `cmd:*`, `cmd -x *`, an absolute path): bare `Bash`, `scripts/*`, interpreters, `docker`, `git` beyond add/commit/switch -c, `gh`, `curl`, `gpg`, shells and runners, an unlisted `scripts/dc` form, hooks-install, promote, release, spawn, despawn | program match on `allowed-tools` | G |
| 5 | Every grant is on its audience's allow-list. `development`: the pinned exec, `scripts/dc` ps/logs/up -d/restart/stop, a script and argument shape registered in `DEV_SCRIPT_RULES`, local `git add`/`commit`/`switch -c`, the listed tools, a registered per-skill addition. `operator`/`both`: Read/Grep/Glob, the skill's registered wrapper subcommands, `scripts/dc ps` and `logs`, `Write(<dir>/*)` for its registered directory only. A program path must be canonical (no `.`, `..`, `//`, trailing `/`), and a repo script must resolve inside `scripts/` through no symlink | positive match | G |
| 6 | No grant of a read-only built-in (`ls`, `cat`, `grep`, `find`, `tail`, `head`, `sed`, `cut`, read-only `git`) | token match | G |
| 7 | Every granted Bash rule is used: its literal prefix (an exact rule: its whole text) appears in the body | substring search | G |
| 8 | Every command in a ` ```bash ` fence, including those inside `$(…)`, backticks, `if`/`while`/`until` conditions and `export`, is granted (an exact rule matches that command only), a read-only built-in that writes nothing (no `> file`, `sed -i`, `sed` `w`/`s///w`/`-f`, `find -exec`, `git --output`), or marked `# prompts` (line) / ` ```bash prompts ` (fence) | per command part, split at `&&` `\|\|` `;` `\|` `&` | G (the list) + J (whether each prompt is deliberate) |
| 9 | Commands written in the granted form (`scripts/dc exec -T web uv run --no-sync …`, not `exec web` without `-T`) | falls out of 8 | G |
| 10 | Description has what-it-does first, `Use when`, and at least one `NOT for` | substring + read | M (presence) + J (quality) |
| 11 | `> **Skill source-of-truth.**` note present, names this path, and says the spec wins (`… this skill is the bug`) | substring | G |
| 12 | The note cites at least one spec as a backticked path, and every one it cites exists | resolve the path | G |
| 13 | `## Best practices for TAP` present with the AGENTS.md link and numbered items that exist in AGENTS.md | read both | M |
| 14 | A "never does / is not" section for any skill whose procedure reaches outward (gh, git push, release, secrets) | read | J |
| 15 | `.claude/skills/<name>` resolves to the canonical dir (in a wired worktree; CI commits only `get-started`) | Read the symlink target | M (local only) |
| 16 | CLAUDE.md table has a row naming the skill; "TAP ships N repo skills" equals the count of `*/skills/*/SKILL.md` | Grep CLAUDE.md, Glob | G |
| 17 | No identifier named `SECRET*` / `TOKEN*` / `PASSWORD*` / `API_KEY*` assigned in examples; planted values use `_LEAK_CANARY` | Grep `\b(SECRET\|TOKEN\|PASSWORD\|API_KEY)[A-Z0-9_]*\s*[:=]` | G |
| 18 | No instance data in examples (real hostnames, account ids, emails) | read | J |
| 19 | The grant is the narrowest that keeps the common path prompt-free (not too broad, not uselessly narrow) | reason per create-skill Step 3 | J |
| 20 | No hedge about whether `allowed-tools` restricts: the docs settle it (pre-approval only) | the guard's `_HEDGE` pattern | G |

## Procedure

1. Glob the target skills. For each, Read `SKILL.md` and run checks 1–20 in order.
2. For checks 7–9, take the commands in ` ```bash ` fences (join `\` continuations, skip heredoc bodies and comment
   lines, judge what a `NAME=$(…)` assignment runs) and match each part against the grant's literal prefixes the way
   Claude Code does: text before the first `*` is literal, a trailing ` *` also matches the bare command, compound
   commands must match per part.
3. Report:

```text
<skill>  audience=<value>  grant=<allowed-tools>
  PASS 1 2 3 …
  FAIL 4  Bash(scripts/dc *) on the never list — SKILL.md:4
  FAIL 7  Bash(gh *) granted, no gh command in the body — SKILL.md:4
  JUDGE 8 `scripts/spawn-session.sh <name>` (SKILL.md:66) marked as prompting: deliberate?
```

4. End with the summary line, and for each J item a one-line recommendation for a human.

## The CI guard

The G checks run in `tap/guards/skills.py` (slug `skill-conformance`, `req-dev-localexec-skill-grants`) on every
`test_guards.py` run, and per skill in `tap/tests/test_skill_conformance.py`, so a failure names the skill. Checks 7–9
started as warnings over a backlog (Q57e); the backlog was drained in the change that added the guard, and
`WARN_CHECKS_ENFORCED` holds them as hard failures. Check 15 stays local; 10 and 13 are candidates for the guard.

## What this skill does not do

It does not fix, rewrite or widen anything; it does not run the guard or any shell command; it does not decide a J
check on its own: it names the evidence and leaves the verdict to the human.
