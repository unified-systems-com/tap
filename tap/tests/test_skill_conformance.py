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
    ],
)
def test_the_never_list_is_refused_in_every_audience(tmp_path: Path, grant: str) -> None:
    skill = _plant(tmp_path, f"description: d\nallowed-tools: Read {grant}\nmetadata:\n  tap-audience: development\n")
    assert any("never list" in p for p in sk.check_skill(skill, tmp_path).hard), grant


@pytest.mark.spec("req-dev-localexec-skill-grants-2")
def test_the_development_allow_list_passes(tmp_path: Path) -> None:
    grant = (
        "Read Write Edit Bash(scripts/dc exec -T web uv run --no-sync *) Bash(scripts/dc ps *) "
        "Bash(scripts/dc logs *) Bash(scripts/dc up -d *) Bash(scripts/dc restart *) Bash(scripts/dc stop *) "
        "Bash(scripts/uuid7 *) Bash(git add *) Bash(git commit *) Bash(git switch -c *)"
    )
    body = (
        "```bash\nscripts/dc exec -T web uv run --no-sync pytest -q\nscripts/dc ps\nscripts/dc logs web\n"
        "scripts/dc up -d web\nscripts/dc restart web\nscripts/dc stop web\nscripts/uuid7\n"
        "git add x\ngit commit -m x\ngit switch -c b\n```\n"
    )
    skill = _plant(tmp_path, f"description: d\nallowed-tools: {grant}\nmetadata:\n  tap-audience: development\n", body)
    assert _findings(skill, tmp_path) == []


@pytest.mark.spec("req-dev-localexec-skill-grants-3")
def test_operator_skills_get_reading_observation_and_one_directory(tmp_path: Path) -> None:
    ok = _plant(
        tmp_path,
        "description: d\nallowed-tools: Read Grep Glob Write(.out/*) Bash(scripts/dc ps *) Bash(scripts/dc logs *)\n"
        "metadata:\n  tap-audience: operator\n",
        "Run `scripts/dc ps` and `scripts/dc logs web`.\n",
        name="op-ok",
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
    assert sk.OPERATOR_WRAPPERS == {"submit-a-bug": frozenset({"scripts/bug-report *"})}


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
