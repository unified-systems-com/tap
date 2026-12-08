"""Which core test files a diff can reach, for the promote's advisory local lane (tap#1799).

The promote's local lane runs in the shadow of the server ``gate``, which runs every core test on
every pull request and stays the only authority (``req-dev-validation-suite-tiers-4``). Running the
whole core walk locally as well cost about 19 minutes of a shared host per promote (2026-12-06), so
the local lane runs only what the diff can reach:

* the changed test files themselves;
* every core test file that imports, directly or through other first-party modules, a changed
  module (a static AST scan, nothing authored, so it cannot drift);
* every test of an app whose non-Python files changed (templates, static files, data), since
  those are read rather than imported;
* the spec readers (``tap/spec_reader_tests.txt``) when a spec changed;
* the guard suite always, because the guards scan the whole tree rather than import it.

**When it cannot tell, it runs everything.** A changed ``conftest.py``, a deleted or renamed module,
a migration, and any changed path outside the apps' Python and data (``pyproject.toml``,
``uv.lock``, ``scripts/``, ``.githooks/``, ``docker/``, ``.github/``, boot records) all select the
full walk. Those are read by tests in ways an import scan cannot see. Documentation alone selects
only the guards.

Honest boundary: an import edge is evidence of reach, not proof of it, and coupling through the
database, settings, or a file read by path is invisible here except where listed above. That is
acceptable only because this lane is advisory and the server ``gate`` runs everything.

Settings-free and import-safe (stdlib + ``tap.source_scan``), so ``scripts/test`` can run it before
Django starts::

    python -m tap.impacted_tests --root /app --changed <file listing changed paths> --write <listing>

Exit 0 writes the narrowed listing; exit 3 means "run the full walk" and prints why.
"""

from __future__ import annotations

import argparse
import ast
import shlex
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from tap.source_scan import first_party_source_roots, iter_parsed_sources

FULL = 3

#: Always run: the guards scan the tree by path, so any source change can red one without an import edge.
ALWAYS = ("tap/tests/test_guards.py",)
SPEC_READERS = "tap/spec_reader_tests.txt"
#: Documentation: changed paths that select nothing beyond the guards. Only the docs tree and prose at
#: the repository root; a text file anywhere else is data an app's tests may read.
_DOC_PREFIXES = ("docs/",)
_ROOT_DOC_SUFFIXES = (".md", ".rst")


@dataclass
class Selection:
    """The narrowed core walk, or the reason it must not be narrowed."""

    files: set[str] = field(default_factory=set)
    reasons: list[str] = field(default_factory=list)
    full: str | None = None


def _module_name(rel: PurePosixPath) -> str:
    parts = list(rel.with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _is_test_file(rel: PurePosixPath) -> bool:
    return "tests" in rel.parts and rel.name.startswith("test_") and rel.suffix == ".py"


def _imports(tree: ast.Module, module: str, is_package: bool) -> set[str]:
    """Every module name this file imports, with relative imports resolved and `from x import y` as both x and x.y."""
    found: set[str] = set()
    package = module if is_package else module.rpartition(".")[0]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base_parts = package.split(".") if package else []
                if node.level > 1:
                    base_parts = base_parts[: len(base_parts) - (node.level - 1)]
                base = ".".join([*base_parts, node.module] if node.module else base_parts)
            else:
                base = node.module or ""
            if base:
                found.add(base)
                found.update(f"{base}.{alias.name}" for alias in node.names)
    # Importing a.b.c runs a/__init__.py and a/b/__init__.py too, so each parent package is imported.
    for name in list(found):
        parts = name.split(".")
        found.update(".".join(parts[:i]) for i in range(1, len(parts)))
    return found


def _pytest_plugins(root: Path) -> list[str]:
    """The modules the pytest configuration loads with `-p` in addopts (pyproject.toml)."""
    path = root / "pyproject.toml"
    if not path.is_file():
        return []
    addopts = tomllib.loads(path.read_text(encoding="utf-8")).get("tool", {}).get("pytest", {})
    addopts = addopts.get("ini_options", {}).get("addopts", "")
    words = shlex.split(addopts if isinstance(addopts, str) else " ".join(addopts))
    return [words[i + 1] for i, word in enumerate(words[:-1]) if word == "-p" and not words[i + 1].startswith("no:")]


def _app_of(rel: PurePosixPath, apps: set[str]) -> str | None:
    return rel.parts[0] if rel.parts and rel.parts[0] in apps else None


def select(root: Path, changed: list[str]) -> Selection:
    """The core test files ``changed`` can reach under ``root``, or the reason to run them all."""
    sel = Selection()
    source_roots = [*first_party_source_roots(root), root / "tap"]
    apps = {r.name for r in source_roots if r.parent == root}

    modules: dict[str, str] = {}  # module name -> repo-relative path
    imports: dict[str, set[str]] = {}
    for parsed in iter_parsed_sources(source_roots):
        rel = PurePosixPath(parsed.path.relative_to(root).as_posix())
        name = _module_name(rel)
        modules[name] = rel.as_posix()
        # Loading any module runs its parent packages' __init__.py first, a test module's included.
        parents = {".".join(name.split(".")[:i]) for i in range(1, len(name.split(".")))}
        imports[name] = _imports(parsed.tree, name, rel.name == "__init__.py") | parents

    # Loaded for every test without an import: the repository-root conftest.py, and the plugins the
    # pytest configuration names with `-p` (tap.pytest_harness). Whatever they import reaches every
    # test, so reaching one of them runs the full walk.
    everywhere = set(_pytest_plugins(root))
    root_conftest = root / "conftest.py"
    if root_conftest.is_file():
        modules["conftest"] = "conftest.py"
        imports["conftest"] = _imports(ast.parse(root_conftest.read_text(encoding="utf-8")), "conftest", False)
        everywhere.add("conftest")

    changed_modules: set[str] = set()
    for raw in sorted(set(changed)):
        rel = PurePosixPath(raw)
        if rel.name == "conftest.py":
            sel.full = f"{raw}: a conftest changed, which can change every test under it"
            return sel
        if not raw or raw.startswith(_DOC_PREFIXES) or (len(rel.parts) == 1 and rel.suffix in _ROOT_DOC_SUFFIXES):
            continue
        # A spec lives in specs/ or an app's own specs/; "specs" deeper in an app's tree is its data.
        if rel.suffix == ".md" and (rel.parts[0] == "specs" or rel.parts[1:2] == ("specs",)):
            sel.reasons.append(f"{raw}: a spec changed, so the spec readers run")
            listing = root / SPEC_READERS
            sel.files.update(
                line.strip()
                for line in listing.read_text(encoding="utf-8").splitlines()
                if line.strip() and not line.startswith("#")
            )
            continue
        app = _app_of(rel, apps)
        if rel.name == "conftest.py":
            sel.full = f"{raw}: a conftest changed, which can change every test under it"
            return sel
        if app is None:
            sel.full = f"{raw}: outside the apps' code and data, read by tests in ways an import scan cannot see"
            return sel
        if "migrations" in rel.parts:
            sel.full = f"{raw}: a migration changed, and the test database is built from every app's models"
            return sel
        if rel.suffix != ".py":
            tests_dir = root / app / "tests"
            hits = (
                {p.relative_to(root).as_posix() for p in tests_dir.rglob("test_*.py")} if tests_dir.is_dir() else set()
            )
            sel.files.update(hits)
            sel.reasons.append(f"{raw}: non-Python file in {app}, so all {len(hits)} of {app}'s test files run")
            continue
        name = _module_name(rel)
        if name not in modules:
            sel.full = (
                f"{raw}: not a parsed module now (deleted, renamed or unparseable), so its importers cannot be traced"
            )
            return sel
        changed_modules.add(name)
        if _is_test_file(rel):
            sel.files.add(rel.as_posix())

    if changed_modules:
        importers: dict[str, set[str]] = {}
        for name, deps in imports.items():
            for dep in deps:
                importers.setdefault(dep, set()).add(name)
        reached = set(changed_modules)
        frontier = list(changed_modules)
        while frontier:
            current = frontier.pop()
            for importer in importers.get(current, ()):
                if importer not in reached:
                    reached.add(importer)
                    frontier.append(importer)
        hit = sorted(everywhere & reached)
        if hit:
            sel.full = f"{', '.join(hit)}: loaded for every test without an import, and it imports a changed module"
            return sel
        tests = {modules[m] for m in reached if _is_test_file(PurePosixPath(modules[m]))}
        # Pytest loads a conftest's fixtures into every test in its directory tree without an import,
        # so a conftest the change reaches selects all of them.
        for m in sorted(reached):
            conftest = PurePosixPath(modules[m])
            if conftest.name == "conftest.py":
                scope = root / conftest.parent
                under = {
                    rel.as_posix()
                    for rel in (PurePosixPath(f.relative_to(root).as_posix()) for f in scope.rglob("*.py"))
                    if _is_test_file(rel)
                }
                tests |= under
                sel.reasons.append(f"{conftest}: imports a changed module, so all {len(under)} test files under it run")
        sel.files.update(tests)
        sel.reasons.append(f"{len(changed_modules)} changed module(s) reach {len(tests)} test file(s) through imports")

    sel.files.update(ALWAYS)
    return sel


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("--root", type=Path, required=True, help="the core walk root")
    parser.add_argument("--changed", type=Path, required=True, help="a file listing the changed paths, one per line")
    parser.add_argument(
        "--write", required=True, help="where to write the narrowed listing; '-' prints it, for a caller on the host"
    )
    args = parser.parse_args(argv)
    changed = [line.strip() for line in args.changed.read_text(encoding="utf-8").splitlines() if line.strip()]
    sel = select(args.root, changed)
    if sel.full is not None:
        sys.stderr.write(f"impacted tests: the full core walk runs — {sel.full}\n")
        return FULL
    for reason in sel.reasons:
        sys.stderr.write(f"impacted tests: {reason}\n")
    missing = sorted(f for f in sel.files if not (args.root / f).is_file())
    if missing:
        sys.stderr.write(f"impacted tests: the full core walk runs — listed files missing: {', '.join(missing)}\n")
        return FULL
    listing = "# GENERATED by tap.impacted_tests for one promote; not committed.\n" + "".join(
        f"{f}\n" for f in sorted(sel.files)
    )
    if args.write == "-":
        sys.stdout.write(listing)
    else:
        Path(args.write).write_text(listing, encoding="utf-8")
    sys.stderr.write(f"impacted tests: {len(sel.files)} core test file(s) selected.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
