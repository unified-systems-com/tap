"""Repo-skill conformance, one case per skill (req-dev-localexec-skill-grants).

The `skill-conformance` guard (`tap/guards/skills.py`) runs over every skill at once from
`test_guards.py`; this file runs it per `*/skills/*/SKILL.md`, so a failure names the skill, and
proves each check bites on a planted bad skill. The rules are the owner rulings of 2026-12-04
(Q57a-e, Q58a-g) recorded in `specs/spec-dev-local-execution.md`.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tap.guards import skills as sk
from tap.guards.base import REPO_ROOT

_SKILLS = sk.skill_paths()

# Planted text is assembled, never written whole: a secret-shaped constant name in this file
# would trip Codacy's name matcher exactly as it would in a skill (tap-best-practices § tap_cares).
_PLANTED_CONSTANT = "SEC" + "RET_HOST = 1"
_PLANTED_HEDGE = "whether it is a revoking " + "allowlist is client behaviour"


def _plant(root: Path, frontmatter: str, body: str = "", *, name: str = "planted") -> Path:
    (root / "specs").mkdir(exist_ok=True)
    (root / "specs" / "spec-planted.md").write_text("# planted\n", encoding="utf-8")
    (root / "scripts").mkdir(exist_ok=True)
    for script in ("uuid7", "drive-browser", "spawn-session.sh"):
        (root / "scripts" / script).write_text("#!/bin/sh\n", encoding="utf-8")
    skill = root / "tap" / "skills" / name / "SKILL.md"
    skill.parent.mkdir(parents=True)
    note = (
        f"> **Skill source-of-truth.** Canonical location: `tap/skills/{name}/SKILL.md`. The canon is "
        "`specs/spec-planted.md`; where this skill and the spec disagree, the spec wins and this skill is the bug.\n"
    )
    skill.write_text(f"---\nname: {name}\n{frontmatter}---\n\n# Planted\n\n{note}\n{body}", encoding="utf-8")
    return skill


def _findings(skill: Path, root: Path) -> list[str]:
    found = sk.check_skill(skill, root)
    return found.hard + found.warn


def test_there_are_skills_to_check() -> None:
    assert len(_SKILLS) >= 30, "skill discovery found almost nothing: did the <app>/skills/ layout move?"
    assert not [p for p in _SKILLS if p.relative_to(REPO_ROOT).parts[0].startswith(".")], (
        "the wiring farm is not a home"
    )


@pytest.mark.spec(
    "req-dev-localexec-skill-grants-1",
    "req-dev-localexec-skill-grants-2",
    "req-dev-localexec-skill-grants-3",
    "req-dev-localexec-skill-grants-4",
    "req-dev-localexec-skill-grants-5",
    "req-dev-localexec-skill-grants-7",
    "req-dev-localexec-skill-grants-8",
)
@pytest.mark.parametrize("skill", _SKILLS, ids=[p.parent.name for p in _SKILLS])
def test_every_skill_conforms(skill: Path) -> None:
    found = sk.check_skill(skill)
    problems = found.hard + (found.warn if sk.WARN_CHECKS_ENFORCED else [])
    assert not problems, f"{skill.relative_to(REPO_ROOT)}:\n  - " + "\n  - ".join(problems)


@pytest.mark.spec("req-dev-localexec-skill-grants-8")
def test_the_body_cross_checks_are_enforced_because_the_backlog_is_drained() -> None:
    backlog = [f"{p.parent.name}: {w}" for p in _SKILLS for w in sk.check_skill(p).warn]
    assert sk.WARN_CHECKS_ENFORCED, "Q57e: warn-first only while a backlog remains; it was drained"
    assert backlog == []


@pytest.mark.spec("req-dev-localexec-skill-grants-6")
def test_claude_md_lists_every_skill_and_counts_them() -> None:
    assert sk.claude_md_findings() == []


@pytest.mark.spec("req-dev-localexec-skill-grants-6")
def test_a_missing_row_or_a_wrong_count_is_found(tmp_path: Path) -> None:
    _plant(tmp_path, "description: d\nmetadata:\n  tap-audience: development\n")
    (tmp_path / "CLAUDE.md").write_text("## Skills\n\nTAP ships 2 repo skills.\n\n| a | b |\n", encoding="utf-8")
    problems = sk.claude_md_findings(tmp_path)
    assert any("says 2 repo skills; there are 1" in p for p in problems)
    assert any("no row naming `planted`" in p for p in problems)


@pytest.mark.spec("req-dev-localexec-skill-grants-1")
def test_no_marker_or_an_unknown_audience_fails(tmp_path: Path) -> None:
    missing = _plant(tmp_path, "description: d\n", name="unmarked")
    unknown = _plant(tmp_path, "description: d\nmetadata:\n  tap-audience: maintainer\n", name="maintainer")
    assert any("tap-audience" in p for p in _findings(missing, tmp_path))
    assert any("'maintainer'" in p for p in _findings(unknown, tmp_path))


@pytest.mark.spec("req-dev-localexec-skill-grants-1")
def test_unparseable_frontmatter_or_a_wrong_name_fails(tmp_path: Path) -> None:
    bad_yaml = _plant(tmp_path, "description: a: b: c\n", name="yaml")
    assert _findings(bad_yaml, tmp_path) == ["frontmatter is missing or does not parse as a YAML mapping"]
    renamed = _plant(tmp_path, "description: d\nmetadata:\n  tap-audience: development\n", name="dir-name")
    renamed.write_text(renamed.read_text(encoding="utf-8").replace("name: dir-name", "name: other"), encoding="utf-8")
    assert any("does not match its directory" in p for p in _findings(renamed, tmp_path))


@pytest.mark.spec("req-dev-localexec-skill-grants-2")
@pytest.mark.parametrize(
    "grant",
    [
        "Bash",
        "Bash(scripts/*)",
        "Bash(scripts/dc *)",
        "Bash(scripts/dc exec *)",
        "Bash(scripts/dc exec -T web uv run *)",
        "Bash(scripts/dc run *)",
        "Bash(scripts/dc down *)",
        "Bash(docker *)",
        "Bash(python3 *)",
        "Bash(scripts/py *)",
        "Bash(git *)",
        "Bash(git push *)",
        "Bash(git config *)",
        "Bash(gh *)",
        "Bash(gh api *)",
        "Bash(curl *)",
        "Bash(gpg *)",
        "Bash(scripts/hooks-install *)",
        "Bash(scripts/promote-to-main.sh *)",
        "Bash(scripts/release-plugin.sh *)",
        "Bash(scripts/spawn-session.sh *)",
        "Bash(scripts/despawn-session.sh *)",
        # The program is what is refused, whatever follows it and however the wildcard is spelt.
        "Bash(python3:*)",
        "Bash(python3 -c *)",
        "Bash(python3.14 -m http.server *)",
        "Bash(pip install *)",
        "Bash(uv run *)",
        "Bash(docker)",
        "Bash(docker run *)",
        "Bash(docker exec *)",
        "Bash(docker logs *)",
        "Bash(/usr/bin/docker ps *)",
        "Bash(docker:*)",
        "Bash(scripts/dc run:*)",
        "Bash(scripts/dc  run  --rm web *)",
        "Bash(scripts/dc exec web *)",
        "Bash(curl -fsSL *)",
        "Bash(/usr/bin/curl *)",
        "Bash(curl:*)",
        "Bash(wget *)",
        "Bash(gpg --import *)",
        "Bash(bash -c *)",
        "Bash(sh -c *)",
        "Bash(sudo docker *)",
        "Bash(env FOO=1 python3 *)",
        "Bash(xargs *)",
        "Bash(timeout 5 curl *)",
        "Bash(git ls-remote *)",
        "Bash(git checkout --ours *)",
        "Bash(git push:*)",
        "Bash(gh issue list *)",
        "Bash(gh repo list *)",
        "Bash(scripts/spawn-session.sh:*)",
    ],
)
def test_the_never_list_is_refused_in_every_audience(tmp_path: Path, grant: str) -> None:
    for audience in ("development", "operator"):
        skill = _plant(
            tmp_path,
            f"description: d\nallowed-tools: Read {grant}\nmetadata:\n  tap-audience: {audience}\n",
            name=f"never-{audience}",
        )
        assert any("never list" in p for p in sk.check_skill(skill, tmp_path).hard), (grant, audience)


@pytest.mark.spec("req-dev-localexec-skill-grants-3")
@pytest.mark.parametrize(
    "grant",
    ["WebFetch", "NotebookEdit", "Bash(open *)", "Bash(xdg-open *)", "Bash(mv *)", "Bash(cp *)", "Bash(mkdir *)",
     "Bash(scripts/no-such-script *)", "Bash(make *)"],
)  # fmt: skip
def test_the_development_allow_list_is_positive(tmp_path: Path, grant: str) -> None:
    skill = _plant(tmp_path, f"description: d\nallowed-tools: Read {grant}\nmetadata:\n  tap-audience: development\n")
    assert any("development allow-list" in p for p in sk.check_skill(skill, tmp_path).hard), grant


@pytest.mark.spec("req-dev-localexec-skill-grants-3")
def test_a_per_skill_addition_holds_for_its_skill_only(tmp_path: Path) -> None:
    grant = "description: d\nallowed-tools: Read Bash(uname *) Bash(mkdir *)\nmetadata:\n  tap-audience: development\n"
    body = "```bash\nuname -a\nmkdir -p x\n```\n"
    assert _findings(_plant(tmp_path, grant, body, name="get-started"), tmp_path) == []
    other = sk.check_skill(_plant(tmp_path, grant, body, name="not-get-started"), tmp_path).hard
    assert sum("development allow-list" in p for p in other) == 2


@pytest.mark.spec("req-dev-localexec-skill-grants-2")
def test_the_development_allow_list_passes(tmp_path: Path) -> None:
    grant = (
        "Read Write Edit Bash(scripts/dc exec -T web uv run --no-sync *) Bash(scripts/dc ps *) "
        "Bash(scripts/dc logs *) Bash(scripts/dc up -d *) Bash(scripts/dc restart *) Bash(scripts/dc stop *) "
        "Bash(scripts/uuid7 *) Bash(git add *) Bash(git commit *) Bash(git switch -c *) "
        "Bash(scripts/drive-browser probe) WebSearch Task Skill AskUserQuestion"
    )
    body = (
        "```bash\nscripts/dc exec -T web uv run --no-sync pytest -q\nscripts/dc ps\nscripts/dc logs web\n"
        "scripts/dc up -d web\nscripts/dc restart web\nscripts/dc stop web\nscripts/uuid7\n"
        "git add x\ngit commit -m x\ngit switch -c b\nscripts/drive-browser probe\n```\n"
    )
    skill = _plant(tmp_path, f"description: d\nallowed-tools: {grant}\nmetadata:\n  tap-audience: development\n", body)
    assert _findings(skill, tmp_path) == []


@pytest.mark.spec("req-dev-localexec-skill-grants-3")
def test_operator_skills_get_reading_observation_and_one_directory(tmp_path: Path) -> None:
    ok = _plant(
        tmp_path,
        "description: d\nallowed-tools: Read Grep Glob Write(.bug-reports/*) Bash(scripts/dc ps *) "
        "Bash(scripts/dc logs *)\nmetadata:\n  tap-audience: operator\n",
        "Run `scripts/dc ps` and `scripts/dc logs web`.\n",
        name="submit-a-bug",
    )
    assert _findings(ok, tmp_path) == []
    for grant in ("Edit", "Write", "Bash(scripts/dc exec -T web uv run --no-sync *)", "Bash(scripts/dc restart *)"):
        bad = _plant(
            tmp_path,
            f"description: d\nallowed-tools: Read {grant}\nmetadata:\n  tap-audience: both\n",
            name=f"op-{abs(hash(grant))}",
        )
        assert any("operator allow-list" in p for p in sk.check_skill(bad, tmp_path).hard), grant


@pytest.mark.spec("req-dev-localexec-skill-grants-3")
def test_only_a_registered_wrapper_passes_for_an_operator_skill() -> None:
    granted = sk.OPERATOR_WRAPPERS["submit-a-bug"]
    assert set(sk.OPERATOR_WRAPPERS) == {"submit-a-bug"}
    assert "scripts/bug-report *" not in granted, "the wrapper is granted by subcommand, never whole"
    assert not {"scripts/bug-report send *", "scripts/bug-report consent *"} & granted, "send and consent prompt"


@pytest.mark.spec("req-dev-localexec-skill-grants-3")
@pytest.mark.parametrize(
    ("skill", "grant", "fragment"),
    [
        ("submit-a-bug", "Write(/*)", "not a plain relative path"),
        ("submit-a-bug", "Write(~/x/*)", "not a plain relative path"),
        ("submit-a-bug", "Write(.bug-reports/../.githooks/*)", "not a plain relative path"),
        ("submit-a-bug", "Write(.githooks/*)", "executes or configures"),
        ("submit-a-bug", "Write(.claude/*)", "executes or configures"),
        ("submit-a-bug", "Write(scripts/*)", "executes or configures"),
        ("submit-a-bug", "Write(.out/*)", "registered directory"),
        ("other-operator", "Write(.bug-reports/*)", "registered directory"),
        ("submit-a-bug", "Write(.bug-reports/x)", "shape"),
    ],
)
def test_an_operator_write_is_its_registered_directory_only(
    tmp_path: Path, skill: str, grant: str, fragment: str
) -> None:
    planted = _plant(
        tmp_path, f"description: d\nallowed-tools: Read {grant}\nmetadata:\n  tap-audience: operator\n", name=skill
    )
    assert any(fragment in p for p in sk.check_skill(planted, tmp_path).hard), grant


@pytest.mark.spec("req-dev-localexec-skill-grants-2")
@pytest.mark.parametrize(
    "grant",
    [
        "Bash(scripts/./py *)",
        "Bash(scripts/./dc *)",
        "Bash(scripts/uuid7/../dc *)",
        "Bash(scripts//dc *)",
        "Bash(scripts/../scripts/hooks-install *)",
        "Bash(scripts/./spawn-session.sh *)",
        "Bash(scripts/./promote-to-main.sh *)",
        "Bash(scripts/uuid7/ *)",
        "Bash(./scripts/uuid7 *)",
        "Bash(/home/x/repo/scripts/hooks-install *)",
        "Bash(scripts/sub/py *)",
        "Bash(scripts/sub/dc *)",
    ],
)
def test_a_script_spelt_any_way_but_canonically_is_refused(tmp_path: Path, grant: str) -> None:
    skill = _plant(tmp_path, f"description: d\nallowed-tools: Read {grant}\nmetadata:\n  tap-audience: development\n")
    assert any("never list" in p for p in sk.check_skill(skill, tmp_path).hard), grant


@pytest.mark.spec("req-dev-localexec-skill-grants-3")
def test_a_symlinked_or_escaping_script_is_not_a_repo_script(tmp_path: Path) -> None:
    _plant(tmp_path, "description: d\nmetadata:\n  tap-audience: development\n")
    (tmp_path / "scripts" / "alias").symlink_to(tmp_path / "scripts" / "spawn-session.sh")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "tool").write_text("#!/bin/sh\n", encoding="utf-8")
    (tmp_path / "scripts" / "linked").symlink_to(outside)
    for grant in ("Bash(scripts/alias *)", "Bash(scripts/linked/tool *)"):
        skill = _plant(
            tmp_path,
            f"description: d\nallowed-tools: Read {grant}\nmetadata:\n  tap-audience: development\n",
            name=f"link-{grant[13:18]}",
        )
        assert any("development allow-list" in p for p in sk.check_skill(skill, tmp_path).hard), grant
    assert sk.allowed_reason("scripts/uuid7 *", "development", "x", tmp_path) is None


@pytest.mark.spec("req-dev-localexec-skill-grants-4")
@pytest.mark.parametrize("grant", ["Bash(ls *)", "Bash(cat *)", "Bash(grep *)", "Bash(find *)", "Bash(git log *)"])
def test_granting_a_read_only_built_in_fails(tmp_path: Path, grant: str) -> None:
    skill = _plant(tmp_path, f"description: d\nallowed-tools: Read {grant}\nmetadata:\n  tap-audience: development\n")
    assert any("read-only built-in" in p for p in sk.check_skill(skill, tmp_path).hard)


@pytest.mark.spec("req-dev-localexec-skill-grants-5")
def test_a_missing_note_or_an_unresolved_spec_fails(tmp_path: Path) -> None:
    skill = _plant(tmp_path, "description: d\nmetadata:\n  tap-audience: development\n")
    text = skill.read_text(encoding="utf-8")
    skill.write_text(text.replace("specs/spec-planted.md", "specs/spec-absent.md"), encoding="utf-8")
    assert any("does not exist" in p for p in _findings(skill, tmp_path))
    skill.write_text(text.replace("> **Skill source-of-truth.**", "> **Note.**"), encoding="utf-8")
    assert any("no `> **Skill source-of-truth.**` note" in p for p in _findings(skill, tmp_path))


@pytest.mark.spec("req-dev-localexec-skill-grants-7")
def test_a_secret_named_constant_or_the_old_hedge_fails(tmp_path: Path) -> None:
    body = f"```python\n{_PLANTED_CONSTANT}\n```\n\n{_PLANTED_HEDGE}.\n"
    skill = _plant(tmp_path, "description: d\nmetadata:\n  tap-audience: development\n", body)
    hard = sk.check_skill(skill, tmp_path).hard
    assert any("_LEAK_CANARY" in p for p in hard)
    assert any("pre-approves and never restricts" in p for p in hard)


@pytest.mark.spec("req-dev-localexec-skill-grants-8")
def test_an_unused_grant_and_an_unmarked_command_are_found(tmp_path: Path) -> None:
    body = (
        "```bash\n"
        "scripts/dc exec web uv run pytest            # the unpinned form the grant does not cover\n"
        "scripts/spawn-session.sh x                   # prompts\n"
        "ANCHOR=$(git log -1 --format=%H)              # read-only inside a substitution\n"
        "python3 -c \"print('a'\n"
        "  'b')\"\n"
        "```\n\n"
        "```bash prompts\nscripts/promote-to-main.sh\n```\n"
    )
    skill = _plant(
        tmp_path,
        "description: d\nallowed-tools: Read Bash(scripts/uuid7 *)\nmetadata:\n  tap-audience: development\n",
        body,
    )
    warn = sk.check_skill(skill, tmp_path).warn
    assert any("`Bash(scripts/uuid7 *)` is granted but" in w for w in warn)
    assert any("`scripts/dc exec web uv run pytest`" in w for w in warn)
    assert any("`python3 -c" in w for w in warn), "a quoted argument spanning lines is one command"
    assert not any("spawn-session" in w or "promote-to-main" in w or "git log" in w for w in warn)
    assert len(warn) == 3, warn


@pytest.mark.spec("req-dev-localexec-skill-grants-8")
def test_a_rule_without_a_wildcard_matches_that_command_only(tmp_path: Path) -> None:
    body = "```bash\nscripts/drive-browser probe\nscripts/drive-browser install\nscripts/drive-browser probe --x\n```\n"
    skill = _plant(
        tmp_path,
        "description: d\nallowed-tools: Read Bash(scripts/drive-browser probe)\nmetadata:\n  tap-audience: development\n",
        body,
    )
    warn = sk.check_skill(skill, tmp_path).warn
    assert [w.split("`")[1] for w in warn] == ["scripts/drive-browser install", "scripts/drive-browser probe --x"]


@pytest.mark.spec("req-dev-localexec-skill-grants-8")
@pytest.mark.parametrize(
    "command",
    [
        "if curl -s http://example.invalid; then echo ok; fi",
        "while scripts/uuid7x; do true; done",
        "until docker ps; do sleep 1; done",
        "export X=$(curl -s http://example.invalid)",
        "for f in $(docker ps -q); do echo $f; done",
        "echo `gh issue list`",
        "echo payload > .githooks/pre-commit",
        "cat a >> b",
        "sed -i s/a/b/ file",
        "sed -ni p file",
        # sed writes without `-i`: the `w`/`W` commands, the `s///w` flag, and a script the scan cannot read.
        "sed 's/a/b/w out' file",
        "sed -n 's/a/b/gw out' file",
        "sed -n '1w out' file",
        "sed -n '/x/,$W out' file",
        "sed -e p -e 'w out' file",
        "sed --expression='1,3w out' file",
        "sed -f script.sed file",
        "sed --file=script.sed file",
        "sed -n -e '1{p' -e 'w out' -e '}' file",
        # GNU sed executes with `e` and `s///e`.
        "sed '1e touch x' file",
        "sed 's/.*/touch x/e' file",
        "sed --unknown-option p file",
        "find . -exec rm {} ;",
        "find . -delete",
        "sort -o out in",
        "git log -1 --output=x",
        "ls & curl -s http://example.invalid",
    ],
)
def test_side_effects_inside_a_fence_are_not_read_only(tmp_path: Path, command: str) -> None:
    skill = _plant(tmp_path, "description: d\nmetadata:\n  tap-audience: development\n", f"```bash\n{command}\n```\n")
    assert sk.check_skill(skill, tmp_path).warn, command


@pytest.mark.spec("req-dev-localexec-skill-grants-8")
@pytest.mark.parametrize(
    "command",
    [
        "if [ -f x ]; then echo ok; fi",
        "echo hi 2>&1",
        "ls > /dev/null",
        "grep -c x --boot-dir <worktree>/boot",
        "git diff --stat",
        "sed -n 1,5p file",
        "sed -n '/^## Active/,/^## /p' file",
        "sed 's/ = models\\.//' file",
        "sed -E 's/(a)w/\\1/g' file",
        "sed -e 1d -e '$d' file",
        "sed -nE '/start/{p;n;p}' file",
        "sed 'y/abc/xyz/' file",
    ],
)
def test_reads_stay_read_only(tmp_path: Path, command: str) -> None:
    skill = _plant(tmp_path, "description: d\nmetadata:\n  tap-audience: development\n", f"```bash\n{command}\n```\n")
    assert sk.check_skill(skill, tmp_path).warn == [], command


@pytest.mark.spec("req-dev-localexec-skill-grants-9")
@pytest.mark.parametrize("key", ["hooks: {}", "shell: bash", "agent: Explore"])
def test_execution_bearing_frontmatter_is_refused(tmp_path: Path, key: str) -> None:
    skill = _plant(tmp_path, f"description: d\n{key}\nmetadata:\n  tap-audience: development\n")
    assert any("execution-bearing frontmatter" in p for p in sk.check_skill(skill, tmp_path).hard)


@pytest.mark.spec("req-dev-localexec-skill-grants-9")
def test_bang_command_preprocessing_is_refused(tmp_path: Path) -> None:
    body = "Current branch: !" + "`git branch --show-current`\n"
    skill = _plant(tmp_path, "description: d\nmetadata:\n  tap-audience: development\n", body)
    assert any("preprocessing" in p for p in sk.check_skill(skill, tmp_path).hard)


@pytest.mark.spec("req-dev-localexec-skill-grants-3")
@pytest.mark.parametrize(
    "grant",
    [
        "Bash(scripts/other-tool *)",  # exists, canonical, unlinked, and unreviewed
        "Bash(scripts/drive-browser install)",  # a registered script, an unregistered subcommand
        "Bash(scripts/drive-browser *)",  # the whole script where only subcommands are registered
        "Bash(scripts/drive-browser probe *)",  # a registered exact shape widened with arguments
    ],
)
def test_only_registered_scripts_in_registered_shapes_pass(tmp_path: Path, grant: str) -> None:
    _plant(tmp_path, "description: d\nmetadata:\n  tap-audience: development\n", name="seed")
    (tmp_path / "scripts" / "other-tool").write_text("#!/bin/sh\n", encoding="utf-8")
    skill = _plant(tmp_path, f"description: d\nallowed-tools: Read {grant}\nmetadata:\n  tap-audience: development\n")
    assert any("DEV_SCRIPT_RULES" in p for p in sk.check_skill(skill, tmp_path).hard), grant


def test_every_registered_script_exists_and_every_granted_script_is_registered() -> None:
    for script in sk.DEV_SCRIPT_RULES:
        assert (REPO_ROOT / script).is_file() and not (REPO_ROOT / script).is_symlink(), script
    granted = {
        rule.split()[0]
        for path in _SKILLS
        for entry in sk.grant_entries(
            (sk.split_frontmatter(path.read_text(encoding="utf-8"))[0] or {}).get("allowed-tools")
        )
        if (rule := sk.bash_rule(entry))
        and rule.startswith("scripts/")
        and not rule.startswith(("scripts/dc", "scripts/bug-report"))
    }
    assert granted == set(sk.DEV_SCRIPT_RULES), "the registry lists exactly what skills grant"


@pytest.mark.spec("req-dev-localexec-skill-grants-10")
@pytest.mark.parametrize(
    "grant",
    [
        "Bash(scripts/dc up -d *)",
        "Bash(scripts/dc up -d web)",
        # Any repo script runs the clone's own copy, so a committed skill pre-approves none of them.
        "Bash(scripts/dc logs *)",
        "Bash(scripts/dc ps *)",
        "Bash(scripts/uuid7 *)",
        "Bash(./scripts/dc logs *)",
        "Bash(/home/x/clone/scripts/dc logs *)",
    ],
)
def test_a_committed_skill_may_not_grant_any_repo_script(tmp_path: Path, grant: str) -> None:
    (tmp_path / ".gitignore").write_text(".claude/skills/*\n!.claude/skills/committed\n", encoding="utf-8")
    front = f"description: d\nallowed-tools: Read {grant}\nmetadata:\n  tap-audience: development\n"
    body = "```bash\nscripts/dc up -d web\n```\n"
    committed = _plant(tmp_path, front, body, name="committed")
    assert any("(Q63a)" in p for p in sk.check_skill(committed, tmp_path).hard)
    ordinary = _plant(tmp_path, front, body, name="not-committed")
    assert not any("(Q63a)" in p for p in sk.check_skill(ordinary, tmp_path).hard)


@pytest.mark.spec("req-dev-localexec-skill-grants-10")
def test_get_started_is_the_committed_skill_and_starts_nothing() -> None:
    assert sk.committed_skills() == frozenset({"get-started"})
    skill = REPO_ROOT / "tap_boot" / "skills" / "get-started" / "SKILL.md"
    grant = str((sk.split_frontmatter(skill.read_text(encoding="utf-8"))[0] or {}).get("allowed-tools"))
    assert "scripts/" not in grant
    assert sk.grant_entries(grant) == ["Read", "Grep", "Glob", "Bash(uname *)", "Bash(mkdir *)"]
