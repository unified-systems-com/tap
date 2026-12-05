---
name: code-profile
description: Measure how big TAP is — running code excluding tests, per module (tap_grid, tap_viz, tap_web, tap_cares, tap_boot, …), with test, migration, template, spec and docs lines beside it — from git at any commit, deterministically. Use for "how much code is there", "how big has the app become", numbers for a presentation or discussion, test-to-code ratios, the largest files, or tracking size change between two commits or releases. NOT for coverage (that is the gryphon coverage ratchet) and not for a quality review.
allowed-tools: Read Grep Glob Bash(scripts/code-profile *)
argument-hint: "[--rev <ref>] [--compare <ref>] [--json] [--top N]"
metadata:
  tap-audience: development
---

# Code profile

> **Skill source-of-truth.** Canonical location: `tap/skills/code-profile/SKILL.md`. `.claude/skills/…` is a wiring symlink (`scripts/wire-skills.sh`). Edit the canonical. The canon is `specs/spec-dev-code-profile.md`; where this skill and the spec disagree, the spec wins and this skill is the bug.

`scripts/code-profile` answers "how much running code is there, excluding tests?" the same way every
time. It reads git (`git ls-tree -r <rev>` + `git cat-file --batch`), never the disk, so untracked
files, `.venv`, `node_modules`, caches and uncommitted edits never count, and the same commit gives
byte-identical output. It is standard-library Python reached through `scripts/py`, so it runs on the
host with no stack. The canon is [`specs/spec-dev-code-profile.md`](../../../specs/spec-dev-code-profile.md);
the rules live once, in `kind_of` in [`tap/code_profile.py`](../../code_profile.py).

## Best practices for TAP

The shared list is [AGENTS.md § Best practices for TAP](../../../AGENTS.md#best-practices-for-tap). For this skill, lead with:

- **Name the evidence behind every claim** (12): quote a number with the commit sha it came from and the command that produced it.
- **Treat specs as canon** (13): a change to what a kind or a line class means is a spec change first, then `kind_of`.


## 1. Run it

| You want | Run |
| --- | --- |
| The report for what is committed now | `scripts/code-profile` |
| Another commit, tag or branch (no checkout needed) | `scripts/code-profile --rev <ref>` |
| What moved between two commits, per module | `scripts/code-profile --compare <base> [--rev <head>]` |
| A snapshot to keep or diff by machine | `scripts/code-profile --json > <file>` |
| More or fewer of the largest files | `--top N` (default 20) |

It profiles a **commit**: commit first (a WIP commit is fine) before quoting a number for work in progress.
It takes about two seconds on the whole tree.

## 2. Read the report

- **Running code by module, excluding tests** is the headline. *Running code* = code lines (not blank,
  comment or docstring) of code-language files (Python, JavaScript, CSS, shell, Dockerfile, Terraform)
  whose kind is `source` or `static`. One column per language, so "Python + JavaScript only" can be read
  off directly. `test code` is the same measure over kind `test`; `test:run` is their ratio.
- **Lines by kind** splits every tracked line into `blank`, `comment`, `docstring`, `code` and
  `unclassified`. For Markdown, text and JSON (no comment syntax) every non-blank line is `code`, meaning
  content.
- **Code lines by module and kind** is the full matrix; `-` means the module has no file of that kind.
- **Python structure**: `def` / `async def` / `class` statements in production source, nested included.
- **Specs**: spec files, requirements and acceptance criteria, counted as `tap.spec_trace` counts them.
- **Largest running-code files**, then **Unclassified files**. This list must be read: a file the
  classifier could not read is counted as `unclassified` lines and named there, never dropped.

## 3. What each kind means

First matching rule wins (`kind_of`):

| Kind | Decided by |
| --- | --- |
| `generated` | lock files, release-please output (`CHANGELOG.md`), compiled `tailwind.css`, `specs/traceability/`, `*/guards/baselines/`, `*.min.*`, `vendor/` |
| `test` | anything under `tests/`, `test_*.py`, `*_test.py`, `conftest.py`, `*.test.js` / `*.test.mjs` |
| `migration` | under `migrations/` |
| `ci` | under `.github/` or `ci/` |
| `spec` | Markdown under a `specs/` directory |
| `docs` | under `docs/` or `wog/`, Markdown elsewhere (skills, READMEs, guides), the licence texts |
| `tooling` | `scripts/`, `.githooks/`, `.devcontainer/`, `.claude/`, `spikes/`, helper code inside a skill |
| `template` | under `templates/`, or HTML anywhere |
| `static` | under `static/` |
| `source` / `data` | everything left: code languages are `source`, the rest (JSON, YAML, TOML, text) `data` |

A **module** is the top-level directory (`(root)` for root files), discovered from the tree, so a new
app appears without a code change. `docker/` counts as `source`: its entrypoint and build scripts ship
in the product image.

## 4. Track change over time

Any past commit can be re-profiled, so history needs no stored state: `--rev <tag>` for a release,
`--compare <older-tag> --rev <newer-tag>` for the delta. When a number is quoted outside the repo (a
slide, a doc), keep the `--json` output beside it: it carries `schema_version` and the full commit sha,
so the figure can be reproduced and compared like for like later. Compare snapshots only when their
`schema_version` matches; if it differs, re-run both commits with the current tool instead.

## 5. When a number looks wrong

- A file in the wrong kind: fix the rule in `kind_of` (and the spec's rule list, and the table test in
  `tap/tests/test_code_profile.py`), never by special-casing the report.
- Anything in **Unclassified files**: read the reason. A Python tokenize failure on committed code is a
  real defect in that file or in the classifier; say which.
- A raw-line comparison with `wc -l` differs by files lacking a final newline (`wc` counts newlines).
