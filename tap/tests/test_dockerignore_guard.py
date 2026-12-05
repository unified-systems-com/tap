"""The `.dockerignore` guard bites on each defect it names (`req-cicd-image-context-3`/`-4`).

`lint_dockerignore` is exercised on seeded text so every defect is proven to fail, naming itself, and the
committed file is proven to conform. `-5` is checked by reading the bind mount that the lanes run from.
"""

from __future__ import annotations

import pytest

from tap.guards.base import REPO_ROOT, defined_requirement_rids
from tap.guards.dockerignore import _normalized, _tree_paths, gitignore_patterns, lint_dockerignore

REASONS = {"req-cicd-image-context-reason-1"}
# The committed file is checked against the live register, as the guard does.
REGISTER = {rid for rid in defined_requirement_rids() if rid.startswith("req-cicd-image-context-reason-")}
LOCAL_STATE = gitignore_patterns((REPO_ROOT / ".gitignore").read_text(encoding="utf-8"))
PATHS = ["tap/tests/fixtures/sbom/merge/sbom.cdx.json", "tap/tests/fixtures/sbom/README.md", "Dockerfile"]
GOOD = (
    "# Fixture SBOMs name vulnerable software on purpose.\n"
    "# spec: req-cicd-image-context-reason-1\n"
    "tap/tests/fixtures/sbom/\n"
)


@pytest.mark.spec("req-cicd-image-context-4")
def test_conforming_file_passes():
    assert lint_dockerignore(GOOD, REASONS, PATHS) == []


@pytest.mark.spec("req-cicd-image-context-4")
@pytest.mark.parametrize(
    ("text", "needle"),
    [
        ("tap/tests/fixtures/sbom/\n", "has no reason comment line"),
        ("# spec: req-cicd-image-context-reason-1\ntap/tests/fixtures/sbom/\n", "no reason sentence"),
        ("# Fixture SBOMs.\ntap/tests/fixtures/sbom/\n", "does not end its comment lines"),
        (
            "# Fixture SBOMs.\n# spec: req-cicd-image-context-reason-9\ntap/tests/fixtures/sbom/\n",
            "names no row of the Reason Register",
        ),
        (
            "# Fixture SBOMs.\n# spec: req-cicd-image-context-1\ntap/tests/fixtures/sbom/\n",
            "names no row of the Reason Register",
        ),
        (GOOD.replace("sbom/\n", "sbom/ # why\n"), "'#' on pattern line"),
        (GOOD + "\n# Nothing here.\n# spec: req-cicd-image-context-reason-1\nno/such/path/\n", "matches no path"),
        (GOOD + "\n# Reinclude.\n# spec: req-cicd-image-context-reason-1\n!no/such/path\n", "matches no path"),
    ],
    ids=[
        "no-reason",
        "no-reason-sentence",
        "no-spec-line",
        "unknown-row",
        "non-reason-row",
        "trailing-hash",
        "stale",
        "stale-negation",
    ],
)
def test_each_defect_fails_naming_itself(text, needle):
    defects = lint_dockerignore(text, REASONS, PATHS)
    assert any(needle in d for d in defects), defects


@pytest.mark.spec("req-cicd-image-context-4")
@pytest.mark.parametrize(
    ("pattern", "path", "expected"),
    [
        ("tap/tests/fixtures/sbom/", "tap/tests/fixtures/sbom/merge/sbom.cdx.json", True),
        ("tap/tests/fixtures/sbom", "tap/tests/fixtures/sbom/README.md", True),
        ("/Dockerfile", "Dockerfile", True),
        ("**/*.cdx.json", "tap/tests/fixtures/sbom/merge/sbom.cdx.json", True),
        ("*.cdx.json", "tap/tests/fixtures/sbom/merge/sbom.cdx.json", False),
        ("tap/tests", "tap/tests_other/x", False),
    ],
)
def test_pattern_matching_follows_docker(pattern, path, expected):
    from tap.guards.dockerignore import _pattern_regex

    assert bool(_pattern_regex(pattern).match(path)) is expected


@pytest.mark.spec("req-cicd-image-context-1")
def test_committed_file_conforms_and_excludes_the_probe_sbom():
    text = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")
    assert lint_dockerignore(text, REGISTER, _tree_paths(), LOCAL_STATE) == []
    first_block = text.split("\n\n")[0].splitlines()
    assert first_block[-2] == "# spec: req-cicd-image-context-reason-1"
    assert first_block[-1] == "tap/tests/fixtures/sbom/"


@pytest.mark.spec("req-cicd-image-context-3")
def test_committed_file_keeps_scripts_out_but_codespace_env_in():
    """Reason 2 (owner ruling 2026-12-04, Q56a): only the script the image runs itself rides along."""
    text = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")
    block = next(b.splitlines() for b in text.split("\n\n") if "# spec: req-cicd-image-context-reason-2" in b)
    assert block[-2:] == ["scripts/*", "!scripts/codespace-env"]
    assert "/app/scripts/codespace-env" in (REPO_ROOT / "docker" / "entrypoint.sh").read_text(encoding="utf-8")


@pytest.mark.spec("req-cicd-image-context-4")
def test_a_gitignored_pattern_is_not_stale_on_a_clean_checkout():
    """Local state (reason 3) is untracked, so a clean checkout has nothing for it to match."""
    text = GOOD + "\n# Session credentials.\n# spec: req-cicd-image-context-reason-1\n.dev-credentials\nlogs/\n"
    assert any("matches no path" in d for d in lint_dockerignore(text, REASONS, PATHS))
    local = gitignore_patterns("# local\n.dev-credentials\n/logs/\n!keep\n")
    assert lint_dockerignore(text, REASONS, PATHS, local) == []
    # A re-include is never exempt: it must name something that exists.
    assert gitignore_patterns("!keep\n") == frozenset()


@pytest.mark.spec("req-cicd-image-context-3")
def test_committed_local_state_block_is_all_gitignored():
    """Reason 3 (owner ruling 2026-12-05, Q59a): every pattern is local state git also ignores."""
    text = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")
    block = next(b.splitlines() for b in text.split("\n\n") if "# spec: req-cicd-image-context-reason-3" in b)
    patterns = [line for line in block if line and not line.startswith("#")]
    assert {".dev-credentials", ".env.local", "tap_secrets/", "logs/", ".codespace-secret-key"} <= set(patterns)
    assert [p for p in patterns if _normalized(p) not in LOCAL_STATE] == []


@pytest.mark.spec("req-cicd-image-context-5")
def test_sbom_fixtures_are_read_from_the_checkout_not_the_image():
    """The excluded fixtures are tracked in the tree the lanes bind-mount over /app."""
    assert (REPO_ROOT / "tap/tests/fixtures/sbom/merge/sbom.cdx.json").is_file()
