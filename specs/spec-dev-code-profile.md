# Code Profile

## Philosophy

"How big is TAP?" gets asked in presentations, in planning, and whenever someone wants to know whether
a module is growing faster than its tests. Answered by hand, it gets a different answer each time: one
session counts raw `wc -l` over `*.py`, another excludes tests by file name and keeps fixtures, a third
runs a tool that walks `.venv`. None of those numbers can be reproduced later, so none of them can be
compared.

`scripts/code-profile` gives one answer, derived the same way every time, from what git tracks at a
named commit. It splits files by **kind** (production source, static assets, templates, tests,
migrations, tooling, CI, specs, docs, data, generated) and lines by **class** (blank, comment,
docstring, code), and reports both per **module** (each top-level directory). The headline it exists
for is *running code excluding tests*. Because it reads a commit rather than the disk, any past
revision can be profiled again, so tracking change over time needs no stored snapshots.

The procedure for using it is the [`code-profile`](../tap/skills/code-profile/SKILL.md) skill.

## Goals

|   |   |  |
| :---: | --- | --- |
| 1. | Reproducible | The same commit gives byte-identical output on any host that can run TAP's host tools. |
| 2. | Honest | Every tracked file is counted in exactly one kind; nothing is skipped silently. |
| 3. | Comparable | Machine-readable output carries a schema version and the commit, and two commits can be diffed per module. |
| 4. | Dependency-free | Python standard library only, runnable on the host before any container exists. |

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-dev-code-profile-source | [Profiles What Git Tracks](#profiles-what-git-tracks) | Implemented | `git ls-tree` + `git cat-file --batch`; deterministic; host-runnable |
| req-dev-code-profile-kinds | [One Classification Table](#one-classification-table) | Implemented | `tap/code_profile.py` `kind_of` |
| req-dev-code-profile-lines | [Line Classes](#line-classes) | Implemented | `tokenize` for Python; scanners for JS, CSS, templates |
| req-dev-code-profile-modules | [Modules Are Discovered](#modules-are-discovered) | Implemented | top-level directory |
| req-dev-code-profile-output | [Report And Snapshot Output](#report-and-snapshot-output) | Implemented | human table, `--json`, `--rev`, `--compare`, `--top` |

### Profiles What Git Tracks
----
RID: `req-dev-code-profile-source`

Status: `Implemented`

The profile is a function of one commit. It lists files with `git ls-tree -r <rev>` and reads every
blob through one `git cat-file --batch` process, so untracked files, `.venv`, `node_modules`, caches,
build output and uncommitted edits cannot enter the count, and `--rev <ref>` profiles any revision
without a checkout. Submodule entries (gitlinks) are another repository's commit and are not files of
this one. A symlink is counted as a file with no lines.

Output is deterministic: files, modules and table rows are sorted, JSON keys are sorted, and nothing
about the machine (wall-clock time, interpreter, paths) is printed. The commit's own committer date is
printed, because it belongs to the commit.

The module is standard-library only and is held to the host syntax floor
(`req-dev-localexec-host-syntax-floor`): `scripts/code-profile` reaches it through `scripts/py -m`,
which the floor checker derives.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-code-profile-source-1 | Tracked blobs only | Implemented | An untracked file and an uncommitted edit to a tracked file do not change the profile of `HEAD`. | |
| req-dev-code-profile-source-2 | Any revision, no checkout | Implemented | `--rev <older-commit>` reports that commit's files and sha while the working tree stays on another commit. | |
| req-dev-code-profile-source-3 | Byte-identical output | Implemented | Two runs on the same commit produce identical bytes in both the human and the JSON form, whichever ref spelling names the commit. | |
| req-dev-code-profile-source-4 | Host-runnable, stdlib only | Implemented | `tap/code_profile.py` is in the host-module set and parses at `HOST_SYNTAX_FLOOR`; it imports nothing outside the standard library and `tap`. | |

### One Classification Table
----
RID: `req-dev-code-profile-kinds`

Status: `Implemented`

Every tracked file belongs to exactly one **kind**, decided by `kind_of` in `tap/code_profile.py`: an
ordered list of rules where the first match wins, each with a one-line comment saying why. It is the
only place the rules live; the report, the JSON and the tests read it. The kinds and their rules, in
order:

1. `generated`: written by a tool. Lock files (`uv.lock`, `package-lock.json`), release-please output
   (`CHANGELOG.md`, `.release-please-manifest.json`), the compiled `tailwind.css`, traceability
   fragments (`specs/traceability/`), ratchet baselines (`*/guards/baselines/`, named generated in
   `.gitattributes`), any `*.min.*` file, anything under a `vendor/` or `vendored/` directory.
2. `test`: anything under a `tests/` directory, `test_*.py`, `*_test.py` (pyproject's
   `python_files`), `conftest.py`, `*.test.js` / `*.test.mjs`.
3. `migration`: under a `migrations/` directory (generated by `makemigrations`).
4. `ci`: under `.github/` or `ci/`.
5. `spec`: Markdown under a `specs/` directory.
6. `docs`: anything under `docs/` or `wog/`, Markdown anywhere else (skills, READMEs, agent guides),
   and the root licence texts.
7. `tooling`: under `scripts/`, `.githooks/`, `.devcontainer/`, `.claude/` or `spikes/`, and the
   helper code a skill ships beside its `SKILL.md`.
8. `template`: under a `templates/` directory, or HTML anywhere.
9. `static`: under a `static/` directory.
10. otherwise `source` for a code language (Python, JavaScript, CSS, shell, Dockerfile, Terraform) and
    `data` for everything else (JSON, YAML, TOML, ignore files, text).

**Running code** is the code lines of files in a code language whose kind is `source` or `static`.
Templates, tests, migrations and tooling are reported beside it, never inside it.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-code-profile-kinds-1 | Exactly one kind | Implemented | Every file tracked at `HEAD` lands in one kind from the closed `KINDS` vocabulary, and the per-kind file counts sum to the tracked-file count. | |
| req-dev-code-profile-kinds-2 | Rules as documented | Implemented | A table of representative paths, one per rule and per ordering conflict, classifies to the kinds listed above. | |
| req-dev-code-profile-kinds-3 | Running code defined once | Implemented | Running code counts only code-language files of kind `source` or `static`; an SVG under `static/` and a test file are excluded. | |

### Line Classes
----
RID: `req-dev-code-profile-lines`

Status: `Implemented`

Every physical line lands in one class: `blank` (whitespace only, wherever it sits), `comment`,
`docstring`, `code`, or `unclassified`. A line holding both code and a comment is code.

- **Python** is read with `tokenize`, not `ast`. The repo uses 3.14-only grammar (PEP 758
  `except A, B:`), which `ast.parse` rejects on the 3.13 a Debian host runs (tap#1353), while
  `tokenize` accepts it on any interpreter at the host floor. A docstring is a statement made only of
  string literals that is the first statement of a module, class or function body. Function and class
  counts are the `def`, `async def` and `class` statements, nested ones included.
- **JavaScript** and **CSS**: `//` (JavaScript only) and `/* */` comments, recognised outside string,
  template-literal and regex-literal text. Terraform adds `#`.
- **Templates** (Django and HTML): `{# #}`, `{% comment %}…{% endcomment %}` and `<!-- -->`.
- **Shell, YAML, TOML, Dockerfile, ignore files**: a line whose first non-blank character is `#`, except
  a line-1 shebang.
- **Markdown, plain text, JSON**: no comment syntax; every non-blank line is content and is reported in
  the `code` column.

A file the classifier cannot read (a tokenize failure, a blob that is not UTF-8) is not dropped: its
lines are counted as `unclassified` and the file is listed by name with the reason. Binary files are
counted as files with no lines.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-code-profile-lines-1 | Python classes and structure | Implemented | Blank, comment, docstring and code lines are classified as defined; on every Python file at `HEAD` the function, class and docstring-line counts equal those `ast` derives on 3.14. | |
| req-dev-code-profile-lines-2 | 3.14 grammar on the floor, nothing dropped | Implemented | A PEP 758 file classifies without `unclassified` lines on the running interpreter; an untokenizable or non-UTF-8 file is counted as `unclassified` lines and listed with its reason. | |
| req-dev-code-profile-lines-3 | JS, CSS and template comments | Implemented | Comment markers inside strings, template literals and regex literals are code; `//`, `/* */`, `{# #}`, `{% comment %}` and `<!-- -->` lines are comments. | |

### Modules Are Discovered
----
RID: `req-dev-code-profile-modules`

Status: `Implemented`

A file's module is its top-level directory (`tap_grid`, `scripts`, `.github`, `specs`), and a file at
the repository root belongs to `(root)`. No module list is written down anywhere, so a new app appears
in the profile by existing.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-code-profile-modules-1 | New directory, new module | Implemented | Committing a file under a new top-level directory adds that module to the profile with no code change. | |

### Report And Snapshot Output
----
RID: `req-dev-code-profile-output`

Status: `Implemented`

The default output is a human report: running code by module and language with test code and the
test-to-running ratio; lines by kind; code lines by module and kind; Python functions and classes per
module; spec files, requirements and acceptance criteria (counted as `tap.spec_trace.load_corpus`
counts them, over the commit's blobs); the largest running-code files (`--top N`, default 20); and the
unclassified files.

`--json` emits the same profile as JSON with sorted keys, a `schema_version` and the full commit sha,
so a snapshot can be stored and compared with a later one. `--compare <ref>` reports per-module
deltas of running code, test code, migration code, files and lines from `<ref>` to `--rev`, in either
form.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-code-profile-output-1 | Human report sections | Implemented | The default report names the commit and carries each section listed above; `--top N` lists N files. | |
| req-dev-code-profile-output-2 | JSON snapshot | Implemented | `--json` parses, carries `schema_version` and the 40-character commit sha, and its running-code totals equal the human report's. | |
| req-dev-code-profile-output-3 | Per-module compare | Implemented | `--compare <base>` reports each module's running and test code at both commits and their difference. | |

## Status Vocabulary

Standard TAP states: `Proposed`, `Approved for Development`, `In Development`, `Implemented`, `Verified`, `Refactoring`, `Deprecating`, `Deprecated`, `Backlog`.
