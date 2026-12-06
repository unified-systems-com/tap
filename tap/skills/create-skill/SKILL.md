---
name: create-skill
description: Author a new TAP repo skill to the house standard — canonical location, frontmatter (name, description, the tap-audience marker, an allowed-tools grant chosen by the audience rule), the body shape every repo skill shares, and the registrations that make it real (CLAUDE.md table and count, wiring, CODEOWNERS, any test that enumerates skills). Use when adding a skill under any `<app>/skills/`, when splitting one skill into two, or when rewriting a skill's frontmatter. Ends by running verify-skill. NOT for editing a skill's procedure alone (edit the canonical SKILL.md and run verify-skill), and NOT for personal skills in ~/.claude/skills.
allowed-tools: Read Write Edit Grep Glob
argument-hint: <owning-app> <skill-name>
metadata:
  tap-audience: development
---

# Create a TAP skill

> **Skill source-of-truth.** Canonical location: `tap/skills/create-skill/SKILL.md`. `.claude/skills/create-skill`
> is a wiring symlink (`scripts/wire-skills.sh`). Edit the canonical. The canon is `specs/spec-dev-local-execution.md`
> (`req-dev-localexec-skill-grants`), which records the owner rulings of 2026-12-04 (Q57a–e, Q58a–g), with the Claude
> Code skills reference (https://code.claude.com/docs/en/skills), the permissions reference
> (https://code.claude.com/docs/en/permissions) and the Agent Skills spec (https://agentskills.io/specification)
> behind it. Where this skill and the spec disagree, the spec wins and this skill is the bug.

A skill is local execution: it is text an agent obeys, plus a frontmatter grant the client acts on before anyone reads
the body. So a skill is reviewed as operator tooling, not as docs. This skill pre-approves no shell command; every
command it mentions goes through the host's normal approval.

## Best practices for TAP

The shared list is [AGENTS.md § Best practices for TAP](../../../AGENTS.md#best-practices-for-tap). For this skill, lead with:

- **Treat specs as canon** (13): the skill cites the spec it implements and loses to it.
- **Name the evidence behind every claim** (12): every grant in `allowed-tools` is justified by a command the body runs.

## What `allowed-tools` is (settled, not client-dependent)

The Claude Code docs settle what older TAP skills used to hedge on:

- `allowed-tools` **pre-approves**; it never restricts. Tools not listed are still callable under the user's
  permission settings. To restrict, use `disallowed-tools` or deny rules.
- The grant lasts for the turn that invokes the skill; it clears when the user sends the next message.
- Deny and ask rules still win. In auto mode the classifier can still block a granted Bash command.
- Claude Code applies a **project** skill's `allowed-tools` even in a `-p` run in a folder never trusted. A committed
  skill (today only `get-started`) is therefore a grant to anyone who clones and runs `-p`.
- A Bash rule matches the command text: everything before the first `*` is literal, a trailing ` *` also matches
  the bare command, compound commands must match per part, and runners like `scripts/dc` or `docker exec` are
  **not** stripped: `Bash(scripts/dc *)` approves anything `docker compose` can do, `exec` of any program and
  `run -v /:/host` included.
- `ls`, `cat`, `head`, `tail`, `grep`, `find`, `wc`, `diff`, `stat` and read-only `git` forms (`status`, `diff`, `log`,
  `show`, `rev-parse`) already run without a prompt. Do not grant them; it is noise that hides the grants that matter.

## Step 1 — decide it is a skill, and where it lives

- One procedure the repo does often, with a canon spec to cite. If there is no spec, say so and ask whether one is
  needed before writing the skill.
- Canonical path: `<owning-app>/skills/<name>/SKILL.md`, in the app that owns the concept (`tap` for repo workflow,
  `tap_grid` for Gryphon, `tap_boot` for sessions, ...). Plugin skills live in the plugin repo.
- `name`: lowercase letters, digits, single hyphens, at most 64 chars, equal to the directory name. Check
  `*/skills/*/` for a collision: `scripts/wire-skills.sh` app-prefixes BOTH skills on a clash, so a duplicate
  silently renames an existing slash command.

## Step 2 — choose the audience

Set `metadata.tap-audience` to exactly one of (owner ruling 2026-12-04, Q57a):

| value | meaning | example |
| --- | --- | --- |
| `development` | runs on a developer box against a session stack or the repo | add-model, run-tests, gryphon-fix-bug |
| `operator` | may run against a real install or real credentials | submit-a-bug |
| `both` | either; held to the operator rule | provision-secrets, read-the-grid |

It goes under `metadata` (the Agent Skills spec's free-form string map; Claude Code ignores its contents), never as a
top-level key. There is no default and no `maintainer` audience (Q58e): outward acts prompt for everyone. A skill
without the marker fails the `skill-conformance` guard.

## Step 3 — choose the grant by the audience rule

List every command the procedure runs (Step 5 writes them), then grant the narrowest set that keeps the common path
prompt-free. A command left out is not forbidden; it prompts. Prompting is the right answer for anything outward,
destructive or rare.

**Never pre-approved, any audience** (Q57b; each is arbitrary code or an outward act). The guard matches the
**program**, whatever follows it and however the wildcard is spelt (`Bash(python3 -c *)`, `Bash(curl:*)` and
`Bash(/usr/bin/docker logs *)` fail like `Bash(python3 *)`):

- bare `Bash`, `Bash(*)`, `Bash(scripts/*)`, `scripts/py`, any `python*`/`pip*`, `uv`/`uvx` on the host
- `docker`, `docker-compose`, `podman`; an unpinned `scripts/dc *`, any other `scripts/dc exec`, `scripts/dc run`,
  `scripts/dc down`, any `-u`/`--user`/`--privileged`
- `git` in any form but the three local verbs below; `gh` in any form, reads included (Q58e: outward acts prompt)
- `curl`, `wget`, `gpg`, `ssh`, `scp`, `rsync`, `nc`; shells and runners (`bash`, `sh`, `env`, `sudo`, `xargs`,
  `eval`, `timeout`, …)
- `scripts/hooks-install`, `scripts/promote-to-main.sh`, `scripts/release-plugin.sh`, `scripts/spawn-session.sh`,
  `scripts/despawn-session.sh` (consent gates and outward or destructive acts stay human)

**`development` may pre-approve only** (Q57c, Q58d), and the guard refuses anything else:

- in-container runs against the session's own stack in exactly one pinned form,
  `Bash(scripts/dc exec -T web uv run --no-sync *)`; write every in-container command in the body in that form
  (an environment variable goes after it: `… --no-sync env NAME=1 pytest …`). It pins the container and the
  runner, not the program: it is arbitrary execution in that container, accepted for development skills
- stack lifecycle that loses nothing: `Bash(scripts/dc ps *)`, `Bash(scripts/dc logs *)`, `Bash(scripts/dc up -d *)`,
  `Bash(scripts/dc restart *)`, `Bash(scripts/dc stop *)`
- a **reviewed** repo script in a **registered** argument shape: `Bash(scripts/uuid7 *)`,
  `Bash(scripts/implements-tag *)`, or one subcommand (`Bash(scripts/drive-browser probe)`); a rule with no `*`
  matches that exact command only. The script and the shape must be listed in the guard's `DEV_SCRIPT_RULES`;
  adding one means reading the script first (no push, PR, release, spawn or consent; an outward read only when
  the script is its own gate) and is a reviewed change
- local git verbs when the skill commits: `Bash(git add *)`, `Bash(git commit *)`, `Bash(git switch -c *)`
- the tools `Read`, `Grep`, `Glob`, `Write`, `Edit`, `WebSearch` (Q58f), and `Task`, `Skill`, `AskUserQuestion`,
  which run nothing themselves
- a named per-skill addition an owner ruling made, registered in the guard's `DEV_SKILL_RULES` (today only
  `get-started`'s `uname` and `mkdir`, Q58a)

A **committed** skill (its `.claude/skills/` link re-included in `.gitignore`; today only `get-started`) reaches
anyone who clones, even in an untrusted `-p` run, so it may not pre-approve any `scripts/` path at all, `scripts/dc`
in any form included (Q63a, widened 2026-12-05): each one runs the clone's own copy of the script.

Everything else prompts, WebFetch included.

**`operator` and `both` may pre-approve only** (Q57d):

- `Read`, `Grep`, `Glob`
- the skill's own vetted wrapper **by subcommand** (`Bash(scripts/bug-report render *)`), registered in the
  guard's `OPERATOR_WRAPPERS` so adding one is a reviewed change; a verb that acts outward or takes consent
  (`send`, `consent`) is left out and prompts
- observation: `Bash(scripts/dc ps *)`, `Bash(scripts/dc logs *)`
- one `Write(<dir>/*)` for the skill's directory registered in `OPERATOR_WRITE_DIRS`, never bare `Write` or
  `Edit`, and never a directory that executes or configures the repository (`.githooks`, `.claude`, `scripts`, …)

No exec, no restart, nothing that writes the grid, migrates or touches a secret. Consider
`disable-model-invocation: true` when the skill has side effects the user should start themselves.

If the skill must restrict rather than pre-approve (a review-only skill), add `disallowed-tools` and say so; a short
`allowed-tools` restricts nothing.

## Step 4 — write the frontmatter

```yaml
---
name: <name>
description: <What it does, in one sentence.> Use when <triggers, in the words a user says>. NOT for <the neighbour
  it is confused with> (that is <other-skill>).
allowed-tools: Read Grep Glob <grants from Step 3, space-separated>
argument-hint: "<args>"        # only if it takes arguments; quote anything starting with [
metadata:
  tap-audience: development    # development | operator | both
---
```

- The block must parse as YAML: quote a `description` holding `: ` (or use `>-`), and an `argument-hint` that
  starts with `[`.
- `description` at most 1024 chars, starts with what it does, carries a `Use when` and at least one `NOT for`
  (see `open-a-pr`, `read-the-grid`, `launch-ui`).
- Use the documented fields only (`name`, `description`, `when_to_use`, `argument-hint`, `allowed-tools`,
  `disallowed-tools`, `disable-model-invocation`, `user-invocable`, `metadata`, ...). Claude Code ignores a misspelt
  field without an error; the guard does not.
- No execution-bearing frontmatter: `hooks`, `shell` and `agent` run something outside `allowed-tools`, so the
  guard refuses them, and a body line using `!`-command preprocessing (it runs before the model reads the skill).

## Step 5 — write the body, in this order

1. `# <Title>`
2. **Source-of-truth note**, in the shape `read-the-grid` uses: a `> **Skill source-of-truth.**` blockquote naming the
   canonical path, the wiring symlink, the canon spec as a backticked repo path, and "where this skill and the spec
   disagree, the spec wins and this skill is the bug". The spec path must resolve.
3. **Grant sentence**: what `allowed-tools` pre-approves and that everything else prompts (`read-the-grid`,
   `drive-browser` model this).
4. **`## Best practices for TAP`**: the AGENTS.md pointer and the two or three numbered items that lead for this task,
   in the shape `open-a-pr` uses.
5. **Why this exists** (optional): the incident or ruling that made it, dated, with the PR or issue.
6. **The procedure**: numbered steps; every command in a ` ```bash ` fence, written exactly as it should run, in the
   form the grant covers. A command left to prompt is marked: a trailing `# prompts` comment on its line, or
   ` ```bash prompts ` on a fence whose every command prompts. The guard holds every fenced command, including those
   inside `$(…)`, conditions and `export`, to one of granted, read-only built-in, or marked; a read-only tool that
   writes (`> file`, `sed -i`, a `sed` `w` command or `s///w` flag, `sed -f`, `find -exec`, `git … --output`) is
   not read-only.
7. **What this skill is not / never does**: the outward or destructive acts left to the human (`close-out-pr`,
   `submit-a-fix`).
8. House rules in examples: never a constant named `SECRET*`, `TOKEN*`, `PASSWORD*` or `API_KEY*`; a planted value is
   `_LEAK_CANARY = "canary-<hex>-must-not-escape"` (`tap-best-practices` § tap_cares). No real hostnames, ids or
   values from an instance.

Keep `SKILL.md` under about 500 lines; move reference material into files beside it. An executable a skill runs goes
under `scripts/` with a header stating what it may and may not do (`scripts/bug-report`, `scripts/drive-browser`).

## Step 6 — register it

1. **CLAUDE.md** § Skills: add a row to the table (a "When you are…" trigger, the skill, and its one hard rule) and
   set "TAP ships N repo skills" to the count of `*/skills/*/SKILL.md`. The guard checks both.
2. **Wiring**: run `scripts/wire-skills.sh` (it prompts) and confirm `.claude/skills/<name>` is a symlink to the
   canonical dir. Do not commit it; `.gitignore` admits only `get-started`.
3. **CODEOWNERS**: `/*/skills/` already owns every in-tree skill, and `/scripts/` falls to the catch-all; a new path
   needs no rule. A skill outside `<app>/skills/`, or a new `.claude/` surface, needs its own rule in the same PR
   (CLAUDE.md § The `.claude/` surface).
4. **Tests that read skills**: if the skill has a schema or invariant (as `submit-a-bug` and `submit-a-fix` do in
   `tap/tests/test_bug_report.py`), add a `@pytest.mark.spec` test for it.
5. Run **verify-skill** on the new skill, then the guard, and fix every failure before opening the PR (`open-a-pr`):

```bash
scripts/dc exec -T web uv run --no-sync pytest tap/tests/test_skill_conformance.py -q -n0 -p no:cacheprovider     # prompts
```

## What this skill does not do

- It does not grant itself a shell. It does not commit, push or open the PR.
- It does not widen an existing skill's grant to make a prompt go away; that is a change reviewed against Step 3.
