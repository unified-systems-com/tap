"""The tap_ai app itself and its agent-steering skill (req-tap-ai-app, req-tap-ai-skill)."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from django.apps import apps

from tap_ai import registry

APP_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = APP_DIR.parent
SKILL = APP_DIR / "skills" / "read-the-grid" / "SKILL.md"


def _app_sources() -> list[Path]:
    """tap_ai's own Python, tests excluded."""
    return [p for p in sorted(APP_DIR.rglob("*.py")) if "tests" not in p.relative_to(APP_DIR).parts]


def _imported_modules(path: Path) -> set[str]:
    """Every module the file imports: ``from a.b import c`` counts as ``a.b``, and as ``a.b.c`` when
    ``a.b`` is a bare package import site like ``from tap_auth import policy``."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.module:
            if "." in node.module:
                found.add(node.module)
            else:
                found.update(f"{node.module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
    return found


@pytest.mark.spec("req-tap-ai-app-1")
def test_installed_with_an_architecture_row() -> None:
    """tap_ai is an installed app, and architecture.md's Subsystems table has a row for it."""
    assert apps.is_installed("tap_ai")
    architecture = (REPO_ROOT / "architecture.md").read_text(encoding="utf-8")
    assert re.search(r"^\| `tap_ai` \| .+\|$", architecture, flags=re.MULTILINE)


@pytest.mark.spec("req-tap-ai-app-2")
def test_no_auth_logic() -> None:
    """tap_ai reads the caller tap_auth bound and asks tap_auth's policy; it validates no token,
    speaks no OAuth and decides no role. Its tap_auth imports are the capability names, the policy
    check and the typed denials, nothing else."""
    allowed = {"tap_auth.capabilities", "tap_auth.policy", "tap_auth.errors"}
    seen: set[str] = set()
    for path in _app_sources():
        imported = _imported_modules(path)
        from_auth = {m for m in imported if m.split(".")[0] == "tap_auth"}
        seen |= from_auth
        assert from_auth <= allowed, f"{path.relative_to(REPO_ROOT)} imports {sorted(from_auth - allowed)}"
        assert not {m for m in imported if m.split(".")[0] in {"allauth", "oauthlib", "jwt", "authlib"}}, path
        source = path.read_text(encoding="utf-8")
        assert "acting_as" not in source and "Group.objects" not in source, path
    assert "tap_auth.policy" in seen, "vacuous: the scan found no tap_auth import at all"


@pytest.mark.spec("req-tap-ai-skill-1")
def test_skill_present_and_maps_questions_to_tools() -> None:
    """The skill sits where scripts/wire-skills.sh looks (``<app>/skills/<name>/SKILL.md``), names
    every registered tool, names the paths it replaces, and AGENTS.md points to it."""
    text = SKILL.read_text(encoding="utf-8")
    assert re.search(r"^name: read-the-grid$", text, flags=re.MULTILINE)
    missing = [t.name for t in registry.all_tools() if f"`{t.name}`" not in text]
    assert missing == [], f"the skill does not name {missing}"
    for replaced in ("manage.py shell", "Raw SQL", "acting_as"):
        assert replaced in text, replaced
    agents = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "tap_ai/skills/read-the-grid/SKILL.md" in agents
