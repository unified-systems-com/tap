"""Model-version guard — every version a type's chain declares is applied by a migration.

`req-grid-entity-model-version` rules 29, 33 and 35. A type's version is raised, its step is
declared, the rows are converted by the migration's own statements (or not at all), and nothing
records the version on a grid that already holds the type. Every other guard is satisfied: the
definition matches its version and the chain has its link. The grid's catalog then stays behind
its rows, silently, until a later version of the same type is applied through the adapter, which
finds the catalog behind and refuses, and boot aborts on every grid older than the raise
(Issue# 1717 - tap: `collection_job` 4 and 5 shipped in v0.6.4 this way and were found by
version 6).

This guard reads each core app's links (`<app>/model_links.py`) and its migrations, and fails for
a step version that no migration of the app carries the type to through
`tap_grid.version_migration.apply_version`. It reads the migrations' source, in the two forms they
use:

- a call that states the type and the version, `apply_version(apps, schema_editor, "widget", to_version=2)`;
- a loop over a module-level table of them, `for slug, version in _VERSIONS: apply_version(..., slug, to_version=version)`.

A call in any other form fails the guard too, so a form it cannot read does not pass unread.

It covers core's apps only, as the fingerprint guard does: a plugin's migrations are in the
plugin's repository.
"""

from __future__ import annotations

import ast
from importlib import import_module
from pathlib import Path
from typing import Any, ClassVar

from tap.guards.base import Guard

ADAPTER = "apply_version"


def _literal(node: ast.AST) -> Any:
    try:
        return ast.literal_eval(node)
    except ValueError, SyntaxError:
        return _UNREAD


_UNREAD = object()


def _is_adapter_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    return (isinstance(func, ast.Name) and func.id == ADAPTER) or (
        isinstance(func, ast.Attribute) and func.attr == ADAPTER
    )


def _call_parts(call: ast.Call) -> tuple[ast.AST | None, ast.AST | None]:
    """The expressions a call gives for the type slug (third positional) and ``to_version``."""
    slug = call.args[2] if len(call.args) >= 3 else None
    version = next((k.value for k in call.keywords if k.arg == "to_version"), None)
    return slug, version


def _value(node: ast.AST | None, bound: dict[str, Any]) -> Any:
    if node is None:
        return _UNREAD
    if isinstance(node, ast.Name):
        return bound.get(node.id, _UNREAD)
    return _literal(node)


def applied_in_source(source: str) -> tuple[set[tuple[str, int]], int]:
    """The (type, version) pairs a migration's source applies, and how many calls could not be read."""
    tree = ast.parse(source)
    tables = {
        node.targets[0].id: _literal(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
    }
    applied: set[tuple[str, int]] = set()
    unread = 0
    seen: set[int] = set()

    def take(call: ast.Call, bound: dict[str, Any]) -> bool:
        slug_node, version_node = _call_parts(call)
        slug, version = _value(slug_node, bound), _value(version_node, bound)
        if isinstance(slug, str) and isinstance(version, int) and not isinstance(version, bool):
            applied.add((slug, version))
            return True
        return False

    # A loop over a module-level table: each row binds the loop's names.
    for loop in (n for n in ast.walk(tree) if isinstance(n, ast.For)):
        rows = tables.get(loop.iter.id, _UNREAD) if isinstance(loop.iter, ast.Name) else _UNREAD
        names = (
            [t.id for t in loop.target.elts if isinstance(t, ast.Name)] if isinstance(loop.target, ast.Tuple) else []
        )
        if rows is _UNREAD or not isinstance(rows, (tuple, list)) or not names:
            continue
        for call in (n for n in ast.walk(loop) if _is_adapter_call(n)):
            read = [
                take(call, dict(zip(names, row, strict=False)))  # type: ignore[arg-type]
                for row in rows
                if isinstance(row, (tuple, list)) and len(row) == len(names)
            ]
            if read and all(read) and len(read) == len(rows):
                seen.add(id(call))
    for call in (n for n in ast.walk(tree) if _is_adapter_call(n) and id(n) not in seen):
        if not take(call, {}):  # type: ignore[arg-type]
            unread += 1
    return applied, unread


def app_problems(owner: str, links: dict[str, Any], migrations: Path) -> list[str]:
    """Every step version of ``owner``'s chains that none of its migrations applies."""
    from tap_grid.version_links import Step

    applied: set[tuple[str, int]] = set()
    problems: list[str] = []
    for path in sorted(migrations.glob("[0-9]*.py")):
        found, unread = applied_in_source(path.read_text())
        applied |= found
        if unread:
            problems.append(
                f"{owner}/migrations/{path.name}: {unread} call(s) of {ADAPTER} whose type or version this guard "
                "cannot read. State them in the call, or loop over a module-level table of them"
            )
    for slug, chain in sorted(links.items()):
        for version, link in sorted(chain.links.items()):
            if isinstance(link, Step) and (slug, version) not in applied:
                problems.append(
                    f"{owner}: {slug} declares a step to version {version}, and no migration of {owner} applies "
                    f"it ({ADAPTER}(apps, schema_editor, {slug!r}, to_version={version})). A grid that already "
                    "holds the type keeps its catalog at the version before, and the next migration of the "
                    "type refuses there"
                )
    return problems


def core_problems() -> list[str]:
    from tap_grid.model_definition import core_states
    from tap_grid.version_links import LINKS_MODULE, LINKS_NAME

    problems: list[str] = []
    for owner in sorted(core_states()):
        try:
            module = import_module(f"{owner}.{LINKS_MODULE}")
        except ModuleNotFoundError as missing:
            if missing.name == f"{owner}.{LINKS_MODULE}":
                continue  # an app that declares no links has no version to apply
            raise
        links = getattr(module, LINKS_NAME, {})
        package = import_module(owner)
        migrations = Path(str(package.__file__)).parent / "migrations"
        problems.extend(app_problems(owner, links, migrations))
    return problems


class ModelVersionAppliedGuard(Guard):
    slug: ClassVar[str] = "model-version-applied"
    map_row: ClassVar[str] = "Model versions applied by a migration"
    rid: ClassVar[str] = "req-grid-entity-model-version"
    description: ClassVar[str] = (
        "Fails when a version one of core's types declares a step to has no migration that applies it "
        "through the version adapter. Without it a version can ship with its rows converted and its "
        "number never recorded: nothing fails until a later version of the same type is migrated, and "
        "then boot aborts on every grid older than the raise (Issue# 1717 - tap)."
    )

    def check(self) -> None:
        problems = core_problems()
        if problems:
            raise AssertionError(
                f"{len(problems)} model version(s) with no migration that applies them:\n  " + "\n  ".join(problems)
            )
