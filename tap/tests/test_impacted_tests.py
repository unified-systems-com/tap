"""The promote lane's narrowed core walk (tap#1799, req-dev-validation-suite-tiers-9).

Each test builds a small tree with two apps, the guards suite and a spec-reader list, then asks
`tap.impacted_tests.select` what a change can reach. The selection runs before Django, from the
files alone, so a temporary tree exercises it the same way a promote does.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tap.impacted_tests import ALWAYS, FULL, main, select


def _write(root: Path, rel: str, text: str = "") -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    for app in ("tap_alpha", "tap_beta"):
        _write(tmp_path, f"{app}/__init__.py")
        _write(tmp_path, f"{app}/apps.py", "")
        _write(tmp_path, f"{app}/tests/__init__.py")
    _write(tmp_path, "tap/__init__.py")
    _write(tmp_path, "tap/tests/__init__.py")
    _write(tmp_path, "tap/tests/test_guards.py", "def test_g() -> None: ...\n")
    _write(tmp_path, "tap_alpha/core.py", "VALUE = 1\n")
    _write(tmp_path, "tap_alpha/helpers.py", "from tap_alpha.core import VALUE\n")
    _write(tmp_path, "tap_alpha/tests/test_core.py", "from tap_alpha import core\n")
    _write(tmp_path, "tap_alpha/tests/test_helpers.py", "from tap_alpha.helpers import VALUE\n")
    _write(tmp_path, "tap_alpha/tests/test_other.py", "import os\n")
    _write(tmp_path, "tap_beta/views.py", "from .models import M\n")
    _write(tmp_path, "tap_beta/models.py", "M = 1\n")
    _write(tmp_path, "tap_beta/tests/test_views.py", "from tap_beta import views\n")
    _write(tmp_path, "tap_beta/templates/page.html", "<p></p>\n")
    _write(tmp_path, "tap/spec_reader_tests.txt", "# generated\ntap_beta/tests/test_views.py\n")
    _write(tmp_path, "specs/spec-x.md", "# spec\n")
    return tmp_path


@pytest.mark.spec("req-dev-validation-suite-tiers-9")
def test_a_changed_module_selects_its_direct_and_transitive_importers(tree: Path) -> None:
    sel = select(tree, ["tap_alpha/core.py"])
    assert sel.full is None
    assert sel.files == {"tap_alpha/tests/test_core.py", "tap_alpha/tests/test_helpers.py", *ALWAYS}


@pytest.mark.spec("req-dev-validation-suite-tiers-9")
def test_relative_imports_are_traced(tree: Path) -> None:
    sel = select(tree, ["tap_beta/models.py"])
    assert sel.files == {"tap_beta/tests/test_views.py", *ALWAYS}


@pytest.mark.spec("req-dev-validation-suite-tiers-9")
def test_a_changed_test_file_runs_and_docs_run_only_the_guards(tree: Path) -> None:
    assert select(tree, ["tap_alpha/tests/test_other.py"]).files == {"tap_alpha/tests/test_other.py", *ALWAYS}
    assert select(tree, ["docs/guide.md", "README.md"]).files == set(ALWAYS)


@pytest.mark.spec("req-dev-validation-suite-tiers-9")
def test_a_spec_change_runs_the_listed_spec_readers(tree: Path) -> None:
    assert select(tree, ["specs/spec-x.md"]).files == {"tap_beta/tests/test_views.py", *ALWAYS}


@pytest.mark.spec("req-dev-validation-suite-tiers-9")
def test_a_non_python_app_file_runs_that_apps_tests(tree: Path) -> None:
    assert select(tree, ["tap_beta/templates/page.html"]).files == {"tap_beta/tests/test_views.py", *ALWAYS}


@pytest.mark.spec("req-dev-validation-suite-tiers-9")
@pytest.mark.parametrize(
    "changed",
    [
        "tap_alpha/tests/conftest.py",
        "tap_alpha/migrations/0002_x.py",
        "pyproject.toml",
        "scripts/test",
        "tap_alpha/gone.py",
    ],
)
def test_what_it_cannot_trace_runs_the_full_walk(tree: Path, changed: str) -> None:
    """A conftest, a migration, a path outside the apps, a deleted module: never narrowed."""
    assert select(tree, [changed]).full


@pytest.mark.spec("req-dev-validation-suite-tiers-9")
def test_main_writes_the_listing_or_exits_full(tree: Path, tmp_path: Path) -> None:
    changed = tmp_path / "changed.txt"
    out = tree / ".tap-impacted" / "core-files.txt"
    out.parent.mkdir()
    changed.write_text("tap_alpha/core.py\n", encoding="utf-8")
    assert main(["--root", str(tree), "--changed", str(changed), "--write", str(out)]) == 0
    listed = [line for line in out.read_text(encoding="utf-8").splitlines() if not line.startswith("#")]
    assert set(listed) == {"tap_alpha/tests/test_core.py", "tap_alpha/tests/test_helpers.py", *ALWAYS}
    changed.write_text("pyproject.toml\n", encoding="utf-8")
    assert main(["--root", str(tree), "--changed", str(changed), "--write", str(out)]) == FULL


@pytest.mark.spec("req-dev-validation-suite-tiers-9")
def test_main_can_print_the_listing_for_a_host_caller(
    tree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """scripts/test runs this in the container and writes the file itself (the container user cannot)."""
    changed = tmp_path / "changed.txt"
    changed.write_text("tap_beta/models.py\n", encoding="utf-8")
    assert main(["--root", str(tree), "--changed", str(changed), "--write", "-"]) == 0
    printed = [line for line in capsys.readouterr().out.splitlines() if not line.startswith("#")]
    assert set(printed) == {"tap_beta/tests/test_views.py", *ALWAYS}


@pytest.mark.spec("req-dev-validation-suite-tiers-9")
def test_a_package_init_change_reaches_dotted_importers(tree: Path) -> None:
    """`import tap_alpha.core` runs tap_alpha/__init__.py, so a change there reaches that importer."""
    _write(tree, "tap_alpha/tests/test_dotted.py", "import tap_alpha.core\n")
    sel = select(tree, ["tap_alpha/__init__.py"])
    assert "tap_alpha/tests/test_dotted.py" in sel.files


@pytest.mark.spec("req-dev-validation-suite-tiers-9")
def test_scripts_test_lists_changes_without_hiding_failures_or_following_links() -> None:
    """Review of PR# 1842 - tap: never through a symlink, a directory per run, renames keep their old
    path, and every listing step's failure is checked. A source check only; the failure paths were
    also run by hand against the real block (a failing sort and a failing selector both ran full)."""
    text = (Path(__file__).resolve().parents[2] / "scripts" / "test").read_text(encoding="utf-8")
    assert "[[ -L .tap-impacted ]]" in text
    assert 'imp_dir=".tap-impacted/run.$$"' in text and 'kill -0 "$old_pid"' in text
    assert 'git diff --no-renames --name-only "$imp_base" > "$imp_dir/diff.txt" || imp_rc=5' in text
    assert '> "$imp_dir/changed.txt" || imp_rc=5; }' in text
    block = text[text.index('imp_dir=".tap-impacted/run.$$"') : text.index("python -m tap.impacted_tests")]
    assert "| sort" not in block and "| " not in block.replace("|| ", "")
    assert '--core-files "$imp_dir/core-files.txt"' in text


@pytest.mark.spec("req-dev-validation-suite-tiers-9")
def test_text_files_are_documentation_only_in_the_docs_tree_or_at_the_root(tree: Path) -> None:
    """Review of PR# 1842 - tap: a text file inside an app is data its tests may read, and one at the
    root outside the docs (requirements.txt) is outside the apps, so neither is documentation."""
    assert select(tree, ["tap_beta/tests/fixtures/example.txt"]).files == {"tap_beta/tests/test_views.py", *ALWAYS}
    assert select(tree, ["tap/spec_reader_tests.txt"]).full is None
    assert "tap/tests/test_guards.py" in select(tree, ["tap/spec_reader_tests.txt"]).files
    assert select(tree, ["requirements.txt"]).full is not None
    assert select(tree, ["docs/notes.txt", "CHANGELOG.md"]).files == set(ALWAYS)


@pytest.mark.spec("req-dev-validation-suite-tiers-9")
def test_a_package_init_reaches_every_module_loaded_under_it(tree: Path) -> None:
    """Review of PR# 1842 - tap: loading a test module runs its packages' __init__.py, import or not."""
    assert "tap_alpha/tests/test_other.py" in select(tree, ["tap_alpha/tests/__init__.py"]).files
    assert "tap_alpha/tests/test_other.py" in select(tree, ["tap_alpha/__init__.py"]).files
    assert "tap_beta/tests/test_views.py" not in select(tree, ["tap_alpha/tests/__init__.py"]).files


@pytest.mark.spec("req-dev-validation-suite-tiers-9")
def test_a_conftest_the_change_reaches_selects_every_test_under_it(tree: Path) -> None:
    """Review of PR# 1842 - tap: fixtures reach every test under a conftest without an import, so a
    conftest the change reaches selects its whole directory tree; a changed one is the full walk."""
    _write(tree, "tap_alpha/tests/conftest.py", "from tap_alpha.core import VALUE\n")
    sel = select(tree, ["tap_alpha/core.py"])
    assert sel.full is None
    assert "tap_alpha/tests/test_other.py" in sel.files  # imports only os; reached through the fixture
    assert "tap_beta/tests/test_views.py" not in sel.files
    assert select(tree, ["docs/conftest.py"]).full is not None


@pytest.mark.spec("req-dev-validation-suite-tiers-9")
def test_what_every_test_loads_without_an_import_runs_the_full_walk(tree: Path) -> None:
    """Review of PR# 1842 - tap: the root conftest and the `-p` plugins load for every test, so a
    module either of them imports reaches every test."""
    _write(tree, "conftest.py", "from tap_alpha.helpers import VALUE\n")
    assert select(tree, ["tap_alpha/core.py"]).full is not None
    (tree / "conftest.py").unlink()
    _write(tree, "tap/harness.py", "from tap_beta.models import M\n")
    _write(tree, "pyproject.toml", '[tool.pytest.ini_options]\naddopts = "-v -p tap.harness -p no:cacheprovider"\n')
    assert select(tree, ["tap_beta/models.py"]).full is not None
    assert select(tree, ["tap_alpha/core.py"]).full is None


@pytest.mark.spec("req-dev-validation-suite-tiers-9")
def test_only_the_spec_directories_hold_specs(tree: Path) -> None:
    """Review of PR# 1842 - tap: a .md under an app's tests is that app's data, not a spec."""
    assert select(tree, ["tap_beta/tests/fixtures/specs/example.md"]).files == {"tap_beta/tests/test_views.py", *ALWAYS}
    _write(tree, "tap_beta/specs/spec-b.md", "# spec\n")
    assert "a spec changed" in " ".join(select(tree, ["tap_beta/specs/spec-b.md"]).reasons)
