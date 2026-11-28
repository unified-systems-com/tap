"""`scripts/code-profile` — the size of TAP by module and kind, at a commit (`specs/spec-dev-code-profile.md`).

Most tests build a throwaway git repository so the commit being profiled is known exactly. Two run
against this repository's own `HEAD`, because the rules are only as good as their fit to the tree
they describe: every file must land in a kind, and the Python counts must agree with `ast`.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest

from tap import code_profile as cp
from tap.host_syntax_floor import host_modules, parses_at_floor

REPO_ROOT = Path(__file__).resolve().parents[2]


def _repo_is_a_readable_checkout() -> bool:
    """False inside a worktree session stack, whose `.git` file points at a host path the container does not mount."""
    try:
        cp.resolve_commit(REPO_ROOT, "HEAD")
    except (OSError, subprocess.CalledProcessError):
        return False
    return True


# The tests that profile this repository's own HEAD need git to read it; CI has a real checkout and runs them.
needs_repo_checkout = pytest.mark.skipif(
    not _repo_is_a_readable_checkout(), reason="git cannot read this repository's HEAD here (a worktree stack)"
)


def _git(root: Path, *args: str) -> str:
    env = {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
        "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
        "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
        "PATH": "/usr/bin:/bin:/usr/local/bin",
        "HOME": str(root),
    }
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True, env=env).stdout


def _commit(root: Path, files: dict[str, str | bytes], message: str = "c") -> str:
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", message)
    return _git(root, "rev-parse", "HEAD").strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _commit(
        root,
        {
            "app_a/models.py": '"""Module doc."""\n\nimport os  # why\n\n\nclass A:\n    """Class doc."""\n\n    def f(self):\n        return os.sep\n',
            "app_a/tests/test_models.py": "def test_x():\n    assert True\n",
            "app_a/migrations/0001_initial.py": "x = 1\n",
            "app_a/static/app_a/x.js": "// c\nconst a = 1;\n",
            "README.md": "# r\n\ntext\n",
        },
    )
    return root


def _profile(root: Path, rev: str = "HEAD", top: int = 20) -> cp.Profile:
    return cp.build_profile(root, rev, top)


def _run(root: Path, *args: str) -> str:
    out = subprocess.run(  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit — running the module IS the test; argv is this interpreter, the module and the test's own flags, no shell  # nosec B603  # noqa: S603
        [sys.executable, "-m", "tap.code_profile", "--root", str(root), *args],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return out.stdout


# --- req-dev-code-profile-source -------------------------------------------------------


@pytest.mark.spec("req-dev-code-profile-source-1")
def test_untracked_files_and_uncommitted_edits_do_not_count(repo: Path) -> None:
    before = json.dumps(_profile(repo), sort_keys=True)
    (repo / "app_a" / "untracked.py").write_text("x = 1\n" * 50, encoding="utf-8")
    (repo / ".venv" / "lib").mkdir(parents=True)
    (repo / ".venv" / "lib" / "site.py").write_text("y = 2\n", encoding="utf-8")
    (repo / "app_a" / "models.py").write_text("z = 3\n" * 500, encoding="utf-8")
    assert json.dumps(_profile(repo), sort_keys=True) == before


@pytest.mark.spec("req-dev-code-profile-source-2")
def test_an_older_revision_profiles_without_a_checkout(repo: Path) -> None:
    first = _git(repo, "rev-parse", "HEAD").strip()
    second = _commit(repo, {"app_b/views.py": "def v():\n    return 1\n"})
    old = _profile(repo, first)
    assert old["commit"] == first
    assert "app_b" not in old["modules"]
    assert "app_b" in _profile(repo)["modules"]
    assert _git(repo, "rev-parse", "HEAD").strip() == second, "profiling an old rev must not move the checkout"


@pytest.mark.spec("req-dev-code-profile-source-3")
def test_output_is_byte_identical_for_the_same_commit(repo: Path) -> None:
    sha = _git(repo, "rev-parse", "HEAD").strip()
    for form in ((), ("--json",)):
        runs = {
            _run(repo, *form),
            _run(repo, *form),
            _run(repo, "--rev", sha, *form),
            _run(repo, "--rev", "main", *form),
        }
        assert len(runs) == 1, f"{form or 'human'} output differs between runs on one commit"


@pytest.mark.spec("req-dev-code-profile-source-4")
def test_the_profiler_is_a_host_module_at_the_floor() -> None:
    rel = "tap/code_profile.py"
    assert rel in host_modules(REPO_ROOT), "scripts/code-profile must reach the module through scripts/py -m"
    assert parses_at_floor((REPO_ROOT / rel).read_text(encoding="utf-8")) == ""
    tree = ast.parse((REPO_ROOT / rel).read_text(encoding="utf-8"))
    imported = {
        (node.module or "").split(".")[0] if isinstance(node, ast.ImportFrom) else alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
    }
    third_party = {name for name in imported if name not in sys.stdlib_module_names and name != "tap"}
    assert third_party == set()


# --- req-dev-code-profile-kinds --------------------------------------------------------


@pytest.mark.spec("req-dev-code-profile-kinds-1")
@needs_repo_checkout
def test_every_tracked_file_lands_in_exactly_one_kind() -> None:
    profile = _profile(REPO_ROOT)
    totals = profile["totals"]
    assert sum(totals[k]["files"] for k in cp.KINDS) == totals["files"]
    files = cp.read_tree(REPO_ROOT, profile["commit"])
    assert {f.kind for f in files} <= set(cp.KINDS)
    assert len(files) == totals["files"]


_KIND_CASES = [
    ("uv.lock", "generated"),
    ("package-lock.json", "generated"),
    ("CHANGELOG.md", "generated"),
    ("tap_web/static/tap_web/css/tailwind.css", "generated"),
    ("specs/traceability/dev-code-profile.md", "generated"),
    ("tap/guards/baselines/mypy.txt", "generated"),
    ("tap_x/static/tap_x/lib.min.js", "generated"),
    ("tap_x/static/vendor/lib.js", "generated"),
    ("tap_grid/tests/test_models.py", "test"),
    ("tap_grid/tests/fixtures/sample.json", "test"),
    ("tap_viz/tests/js/zoom_settle_runtime.mjs", "test"),
    ("tap_web/tests/js/table_columns.test.mjs", "test"),
    ("tap/test_settings.py", "test"),
    ("conftest.py", "test"),
    ("tap_grid/thing_test.py", "test"),
    ("tap_web/templates/tap_web/tests/fixture.html", "test"),  # tests/ outranks templates/
    ("tap_grid/migrations/0001_initial.py", "migration"),
    (".github/workflows/product-lines.yml", "ci"),
    ("ci/terraform/codebuild-runners/main.tf", "ci"),
    ("specs/spec-dev-code-profile.md", "spec"),
    ("tap_grid/specs/spec-grid-search.md", "spec"),
    ("docs/misc/probe.py.txt", "docs"),
    ("wog/wog.txt", "docs"),
    ("README.md", "docs"),
    ("tap/skills/run-tests/SKILL.md", "docs"),
    ("LICENSE", "docs"),
    ("scripts/spawn-session.sh", "tooling"),
    (".githooks/precommit_secret_scan.py", "tooling"),
    ("spikes/fips/Dockerfile.fips", "tooling"),
    ("tap_web/skills/drive-browser/mint_session.py", "tooling"),
    ("tap_web/templates/tap_web/base.html", "template"),
    ("tap_web/templates/account/messages/logged_in.txt", "template"),
    ("tap_viz/static/tap_viz/js/panel-graph.js", "static"),
    ("tap_web/static/tap_web/icons/trigger-push.svg", "static"),
    ("tap_grid/models.py", "source"),
    ("docker/entrypoint.sh", "source"),
    ("Dockerfile", "source"),
    ("tailwind.config.js", "source"),
    ("boot/core.boot.json", "data"),
    ("pyproject.toml", "data"),
    (".gitignore", "data"),
    ("tap/guards/guard_manifest.txt", "data"),
]


@pytest.mark.spec("req-dev-code-profile-kinds-2")
@pytest.mark.parametrize(("path", "kind"), _KIND_CASES)
def test_kind_rules_as_documented(path: str, kind: str) -> None:
    assert cp.kind_of(path, cp.language_of(path, b"")) == kind


@pytest.mark.spec("req-dev-code-profile-kinds-3")
def test_running_code_is_code_languages_in_source_and_static(tmp_path: Path) -> None:
    root = tmp_path / "r"
    root.mkdir()
    _git(root, "init", "-q")
    _commit(
        root,
        {
            "app/views.py": "x = 1\ny = 2\n",
            "app/static/app/a.js": "let a = 1;\n",
            "app/static/app/icon.svg": "<svg>\n</svg>\n",
            "app/tests/test_views.py": "def test_v():\n    pass\n",
            "app/templates/app/p.html": "<p>\n</p>\n",
        },
    )
    profile = _profile(root)
    assert profile["running_code_by_module_language"] == {"app": {"javascript": 1, "python": 2}}
    assert cp.module_summary(profile)["app"]["running"] == 3
    assert cp.module_summary(profile)["app"]["test"] == 2


# --- req-dev-code-profile-lines --------------------------------------------------------

_PY = '''#!/usr/bin/env python3
"""Module docstring,
over two lines."""

import os  # trailing comment keeps it code

# a comment


@decorator
class Thing:
    """Class docstring."""

    attr = "not a docstring"

    async def run(self):
        """Method docstring."""
        text = """a multi-line
string that is code"""
        return text

    def other(self): return 1


def outer():
    def inner():
        pass

    "a string expression that is not first"
    return inner
'''


@pytest.mark.spec("req-dev-code-profile-lines-1")
def test_python_line_classes_and_structure() -> None:
    result = cp.classify_python(_PY)
    assert result.functions == 4
    assert result.classes == 1
    lines = result.lines
    assert lines["docstring"] == 4  # module (2 lines), class (1), method (1)
    assert lines["comment"] == 2  # shebang line and `# a comment`
    assert lines["blank"] == 10
    assert sum(lines.values()) == len(_PY.splitlines())
    assert lines["unclassified"] == 0


@pytest.mark.spec("req-dev-code-profile-lines-1")
@needs_repo_checkout
def test_python_counts_agree_with_ast_on_every_file_at_head() -> None:
    """The tokenize counts are an independent derivation; ast on 3.14 is the oracle."""
    files = [f for f in cp.read_tree(REPO_ROOT, cp.resolve_commit(REPO_ROOT, "HEAD")) if f.language == "python"]
    assert files
    mismatches = []
    for f in files:
        text = f.blob.decode("utf-8-sig")
        tree = ast.parse(text)
        functions = sum(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) for n in ast.walk(tree))
        classes = sum(isinstance(n, ast.ClassDef) for n in ast.walk(tree))
        doc_rows: set[int] = set()
        for n in ast.walk(tree):
            if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body:
                first = n.body[0]
                if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                    if isinstance(first.value.value, str) and first.end_lineno is not None:
                        doc_rows.update(range(first.lineno, first.end_lineno + 1))
        physical = cp.split_lines(text)
        docstring = sum(1 for row in doc_rows if physical[row - 1].strip())
        got = (f.count.functions, f.count.classes, f.count.lines["docstring"])
        if got != (functions, classes, docstring):
            mismatches.append((f.path, got, (functions, classes, docstring)))
    assert mismatches == []


_PEP758 = "try:\n    pass\nexcept OSError, ValueError:\n    pass\n"


@pytest.mark.spec("req-dev-code-profile-lines-2")
def test_pep758_grammar_classifies_on_the_running_interpreter() -> None:
    result = cp.classify(_PEP758.encode(), "python", "source")
    assert result.unclassified_reason == ""
    assert result.lines == {"blank": 0, "comment": 0, "docstring": 0, "code": 4, "unclassified": 0}


@pytest.mark.spec("req-dev-code-profile-lines-2")
def test_an_unreadable_file_is_counted_and_listed_not_dropped(repo: Path) -> None:
    _commit(
        repo,
        {
            "app_a/broken.py": 'x = """never closed\ny = 2\nz = 3\n',
            "app_a/latin1.py": b"# caf\xe9\nx = 1\n",
        },
    )
    profile = _profile(repo)
    listed = {f["path"]: f for f in profile["unclassified_files"]}
    assert set(listed) == {"app_a/broken.py", "app_a/latin1.py"}
    assert listed["app_a/broken.py"]["lines"] == 3
    assert listed["app_a/latin1.py"]["lines"] == 2
    assert all(f["reason"] for f in listed.values())
    assert profile["modules"]["app_a"]["source"]["unclassified"] == 5
    assert profile["totals"]["source"]["files"] == 3
    assert "app_a/broken.py" in cp.render_text(profile)


_JS = r"""// line comment
const url = "http://example.com"; // code with a trailing comment
const re = /\/\*not a comment/g;
const t = `a ${b ? `nested // ${c}` : "x"} /* still template */`;
/* block
   comment */
const d = a / b; /* trailing */
`multi-line
// template text`;
"""


@pytest.mark.spec("req-dev-code-profile-lines-3")
def test_javascript_comments_outside_strings_templates_and_regexes() -> None:
    lines = cp.classify_c_like(_JS, "javascript").lines
    assert lines["comment"] == 3  # line 1, and the two lines of the block comment
    assert lines["code"] == 6
    assert sum(lines.values()) == len(_JS.splitlines())


@pytest.mark.spec("req-dev-code-profile-lines-3")
def test_css_and_template_comments() -> None:
    css = '/* header */\na::after { content: "/* no */"; }\n\n/*\n multi\n*/\n'
    assert cp.classify_c_like(css, "css").lines == {
        "blank": 1,
        "comment": 4,
        "docstring": 0,
        "code": 1,
        "unclassified": 0,
    }
    html = (
        "{% load static %}\n{% comment %}\n  a note\n{% endcomment %}\n{# one-line #}\n"
        "<!-- html\n comment -->\n<p>{{ x }}</p> {# trailing #}\n"
    )
    lines = cp.classify_markup(html, template=True).lines
    assert lines["comment"] == 6
    assert lines["code"] == 2


# --- req-dev-code-profile-modules ------------------------------------------------------


@pytest.mark.spec("req-dev-code-profile-modules-1")
def test_a_new_top_level_directory_is_a_new_module(repo: Path) -> None:
    assert sorted(_profile(repo)["modules"]) == ["(root)", "app_a"]
    _commit(repo, {"tap_new/apps.py": "class C:\n    pass\n"})
    assert sorted(_profile(repo)["modules"]) == ["(root)", "app_a", "tap_new"]
    assert cp.module_of("README.md") == "(root)"
    assert cp.module_of("tap_grid/gryphon/executor.py") == "tap_grid"


# --- req-dev-code-profile-output -------------------------------------------------------


@pytest.mark.spec("req-dev-code-profile-output-1")
def test_human_report_sections(repo: Path) -> None:
    sha = _git(repo, "rev-parse", "HEAD").strip()
    text = _run(repo, "--top", "1")
    assert sha in text
    for heading in (
        "Running code by module, excluding tests",
        "Lines by kind, all modules",
        "Code lines by module and kind",
        "Python structure, production source",
        "Specs:",
        "Largest running-code files (top 1)",
        "Unclassified files",
    ):
        assert heading in text
    largest = text.split("Largest running-code files (top 1)")[1].split("Unclassified")[0]
    assert "app_a/models.py" in largest and "x.js" not in largest


@pytest.mark.spec("req-dev-code-profile-output-2")
def test_json_snapshot_carries_schema_and_commit(repo: Path) -> None:
    data = json.loads(_run(repo, "--json"))
    assert data["schema_version"] == cp.SCHEMA_VERSION
    assert data["commit"] == _git(repo, "rev-parse", "HEAD").strip()
    assert len(data["commit"]) == 40
    running = sum(sum(row.values()) for row in data["running_code_by_module_language"].values())
    total_row = next(line for line in cp.render_text(data).splitlines() if line.startswith("TOTAL"))
    assert f"{running:,}" in total_row.split()


@pytest.mark.spec("req-dev-code-profile-output-3")
def test_compare_reports_per_module_deltas(repo: Path) -> None:
    base = _git(repo, "rev-parse", "HEAD").strip()
    _commit(repo, {"app_a/views.py": "a = 1\nb = 2\n", "app_a/tests/test_views.py": "def test_v():\n    pass\n"})
    delta = json.loads(_run(repo, "--compare", base, "--json"))
    assert delta["base_commit"] == base
    row = delta["modules"]["app_a"]
    assert row["running"]["delta"] == 2
    assert row["test"]["delta"] == 2
    assert row["running"]["head"] == row["running"]["base"] + 2
    text = _run(repo, "--compare", base)
    assert "app_a" in text and "+2" in text
