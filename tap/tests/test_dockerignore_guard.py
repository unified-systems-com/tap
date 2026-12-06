"""The `.dockerignore` guard bites on each defect it names (`req-cicd-image-context-3`/`-4`).

`lint_dockerignore` is exercised on seeded text so every defect is proven to fail, naming itself, and the
committed file is proven to conform. `-5` is checked by reading the bind mount that the lanes run from.
"""

from __future__ import annotations

import pytest

from tap.guards.base import REPO_ROOT, defined_requirement_rids
from tap.guards.dockerignore import (
    _pattern_regex,
    _tree_paths,
    covers_git_scope,
    gitignore_patterns,
    lint_dockerignore,
)

REASONS = {"req-cicd-image-context-reason-1"}
LOCAL = "req-cicd-image-context-reason-3"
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
    reasons = REASONS | {LOCAL}
    text = GOOD + f"\n# Session credentials.\n# spec: {LOCAL}\n**/.dev-credentials\nlogs/\n"
    assert any("matches no path" in d for d in lint_dockerignore(text, reasons, PATHS))
    # git: `.dev-credentials` at any depth, `/logs/` at the root only.
    # The re-include sits above the ignores, as in the committed file: below them it would withhold both.
    local = gitignore_patterns("# local\n!keep\n.dev-credentials\n/logs/\n")
    assert lint_dockerignore(text, reasons, PATHS, local) == []
    # A re-include is read as one (git takes the last match), never as an ignore.
    assert gitignore_patterns("!keep\n") == (("keep", False, True),)


@pytest.mark.spec("req-cicd-image-context-4")
def test_only_the_local_state_block_is_exempt():
    """The reviewer's case: a gitignored name under the scanner-fixture reason is still a stale line."""
    text = GOOD + "\n# Not local state.\n# spec: req-cicd-image-context-reason-1\n**/.dev-credentials\n"
    local = gitignore_patterns(".dev-credentials\n")
    assert any("'**/.dev-credentials' matches no path" in d for d in lint_dockerignore(text, REASONS, PATHS, local))


@pytest.mark.spec("req-cicd-image-context-4")
@pytest.mark.parametrize(
    ("gitignore", "pattern", "exempt"),
    [
        # The reviewer's case: ignored, then re-included. Git tracks it, so it is not local state.
        (".env.local\n!.env.local", "**/.env.local", False),
        ("/tap_secrets\n!/tap_secrets", "tap_secrets", False),
        # A re-include matching the name by glob, at another depth, or below a named directory.
        ("*.secret.json\n!keep.secret.json", "**/*.secret.json", False),
        (".env.local\n!nested/.env.local", "**/.env.local", False),
        ("logs/\n!logs/keep.log", "**/logs/", False),
        ("logs/\n!**/logs", "**/logs/", False),
        # An ignore after the re-include wins again: git takes the LAST matching rule.
        (".env.local\n!.env.local\n.env.local", "**/.env.local", True),
        # The #1724 review's case: a wildcard re-include whose match set meets the ignore's
        # (`.env.dev.local`) though neither pattern matches the other's text.
        (".env.*.local\n!**/.env.dev.*", "**/.env.*.local", False),
        (".env.*.local\n!.env.dev.*", "**/.env.*.local", False),
        # Conservative: a pattern at any depth is never shown disjoint from a later re-include, so
        # even an unrelated name withholds the exemption; local state goes after every re-include.
        (".env.local\n!.env.example", "**/.env.local", False),
        ("/tap_secrets\n!**/get-started", "tap_secrets", False),
        ("/tap_secrets\n!tap_secrets_doc", "tap_secrets", False),  # depth-free in git: any depth
        ("/tap_secrets\n!/tap_secrets/keep", "tap_secrets", False),  # a prefix: one names the other's inside
        # Provably disjoint: both root-anchored, no `**`, and some segment cannot be one segment of both.
        ("/tap_secrets\n!.claude/skills/get-started", "tap_secrets", True),
        ("/tap_secrets\n!/plugins/*/vendor/", "tap_secrets", True),
        ("boot/*__dev.boot.json\n!/boot/keep.json", "boot/*__dev.boot.json", True),
        ("boot/*__dev.boot.json\n!/boot/x__dev.boot.json", "boot/*__dev.boot.json", False),
        ("boot/*__dev.boot.json\n!/boot/*.json", "boot/*__dev.boot.json", False),  # two globs: unproven
        ("boot/*__dev.boot.json\n!/boot/[a]__dev.boot.json", "boot/*__dev.boot.json", False),  # a class: unmodelled
    ],
)
def test_a_later_re_include_withholds_the_exemption(gitignore, pattern, exempt):
    assert covers_git_scope(pattern, gitignore_patterns(gitignore + "\n")) is exempt


@pytest.mark.spec("req-cicd-image-context-4")
def test_the_committed_gitignore_keeps_local_state_after_every_re_include():
    """The conservative overlap check is why: a re-include below the local-state section would withhold
    its exemptions, and could un-ignore a secret (a `.env.local` under `plugins/*/vendor/`)."""
    lines = [ln.strip() for ln in (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()]
    last_reinclude = max(i for i, ln in enumerate(lines) if ln.startswith("!"))
    for name in (".env.local", ".env.*.local", ".dev-credentials", "logs/", "*.secret.json", "/tap_secrets"):
        assert lines.index(name) > last_reinclude, name


@pytest.mark.spec("req-cicd-image-context-4")
def test_a_re_included_local_state_line_is_stale_again():
    text = GOOD + f"\n# Local state.\n# spec: {LOCAL}\n**/.env.local\n"
    reasons = REASONS | {LOCAL}
    assert lint_dockerignore(text, reasons, PATHS, gitignore_patterns(".env.local\n")) == []
    defects = lint_dockerignore(text, reasons, PATHS, gitignore_patterns(".env.local\n!.env.local\n"))
    assert any("'**/.env.local' matches no path" in d for d in defects), defects


@pytest.mark.spec("req-cicd-image-context-4")
@pytest.mark.parametrize(
    ("gitignore", "pattern", "exempt"),
    [
        (".env.local", ".env.local", False),  # git: any depth; Docker: root only — narrower
        (".env.local", "**/.env.local", True),
        ("/tap_secrets", "tap_secrets", True),  # both root-anchored
        ("/tap_secrets", "tap_secrets/", True),  # Docker cleans the trailing slash away
        ("/tap_secrets", "**/tap_secrets", True),  # wider than git is still covered
        ("boot/*__dev.boot.json", "boot/*__dev.boot.json", True),  # a mid-slash anchors in git
        ("logs/", "logs/", False),
        ("logs/", "**/logs/", True),
        ("*.secret.json", "*.secret.json", False),
        ("*.secret.json", "**/*.secret.json", True),
        (".env.local", "**/.env.other", False),  # not the same name at all
        # A leading `**/` in git means any depth, never anchored, though the pattern holds a slash.
        ("**/.env.local", ".env.local", False),
        ("**/.env.local", "**/.env.local", True),
        ("**/a/b.txt", "a/b.txt", False),  # any-depth `a/b.txt` in git; root only in Docker
        ("**/a/b.txt", "**/a/b.txt", True),
        ("/a/b.txt", "a/b.txt", True),
        ("tap_secrets/", "tap_secrets/", False),  # trailing slash only: still any depth in git
    ],
)
def test_the_exemption_needs_at_least_gits_scope(gitignore, pattern, exempt):
    assert covers_git_scope(pattern, gitignore_patterns(gitignore + "\n")) is exempt


@pytest.mark.spec("req-cicd-image-context-3")
def test_committed_local_state_block_is_all_gitignored():
    """Reason 3 (owner ruling 2026-12-05, Q59a): every pattern is local state git also ignores, at git's scope."""
    text = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")
    block = next(b.splitlines() for b in text.split("\n\n") if "# spec: req-cicd-image-context-reason-3" in b)
    patterns = [line for line in block if line and not line.startswith("#")]
    assert {"**/.dev-credentials", "**/.env.local", "tap_secrets", "**/logs/", "**/.codespace-secret-key"} <= set(
        patterns
    )
    assert [p for p in patterns if not covers_git_scope(p, LOCAL_STATE)] == []


@pytest.mark.spec("req-cicd-image-context-3")
def test_a_tap_secrets_symlink_is_excluded_like_a_directory(tmp_path):
    """In a session worktree `tap_secrets` is a symlink to the shared host secret set. The build context
    carries it as an entry of its own; the committed pattern excludes that entry, and anything a build
    could reach below it, exactly as it excludes a real directory."""
    shared = tmp_path / "shared-secrets"
    (shared / "github_core").mkdir(parents=True)
    (shared / "github_core" / "collector.secret.json").write_text("{}", encoding="utf-8")
    tree = tmp_path / "worktree"
    tree.mkdir()
    (tree / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (tree / "tap_secrets").symlink_to(shared, target_is_directory=True)
    paths = _tree_paths(tree)
    assert "tap_secrets" in paths, "the symlink is an entry of the build context"
    assert not [p for p in paths if p.startswith("tap_secrets/")], "the walk followed the symlink"

    text = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")
    block = next(b.splitlines() for b in text.split("\n\n") if "# spec: req-cicd-image-context-reason-3" in b)
    patterns = [line for line in block if line and not line.startswith("#")]
    assert "tap_secrets" in patterns and "tap_secrets/" not in patterns
    excluded = [p for p in paths if any(_pattern_regex(pattern).match(p) for pattern in patterns)]
    assert excluded == ["tap_secrets"]
    for below in ("tap_secrets/github_core/collector.secret.json", "tap_secrets/x"):
        assert _pattern_regex("tap_secrets").match(below), below
    # Not stale even with no exemption at all: the guard sees the symlink as a path of the tree.
    defects = lint_dockerignore(text, REGISTER, paths, ())
    assert defects and not [d for d in defects if "'tap_secrets'" in d], defects


@pytest.mark.spec("req-cicd-image-context-3")
@pytest.mark.parametrize(
    "path",
    [".env.local", "nested/.env.local", "plugins/x/.env.dev.local", "a/b/.dev-credentials", "sub/logs/run.log"],
)
def test_a_nested_copy_of_local_state_is_excluded(path):
    """The reviewer's case: a nested `.env.local` git ignores is excluded from the build context too."""
    text = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")
    block = next(b.splitlines() for b in text.split("\n\n") if "# spec: req-cicd-image-context-reason-3" in b)
    patterns = [line for line in block if line and not line.startswith("#")]
    assert any(_pattern_regex(p).match(path) for p in patterns), path


@pytest.mark.spec("req-cicd-image-context-5")
def test_sbom_fixtures_are_read_from_the_checkout_not_the_image():
    """The excluded fixtures are tracked in the tree the lanes bind-mount over /app."""
    assert (REPO_ROOT / "tap/tests/fixtures/sbom/merge/sbom.cdx.json").is_file()
