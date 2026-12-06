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
`tap_grid.version_migration.apply_version`. It reads the migrations' source. A call counts only where every run
of the migration reaches it: as a statement of the body of the module-level function a `RunPython`
in the migration's `operations` names as its forward callable. There it is read in the two forms
the migrations use:

- the call as a statement, stating the type and the version: `apply_version(apps, schema_editor, "widget", to_version=2)`,
  or that call with its report kept under a name: `report = apply_version(...)`;
- a loop, itself a statement of that body, over a module-level table of them, whose body is the
  call and statements that can neither skip a row nor change what the call is given:
  `for slug, version in _VERSIONS: apply_version(..., slug, to_version=version)`.

A call counts only while nothing before it can leave the function without running it. From the
first statement of the forward callable that holds a `return` or a `raise` anywhere in it (an
`if` that returns early, a `try` whose handler returns, a loop that raises), no later call is
counted: the guard cannot say which runs reach it, so it says none does (PR# 1715 - tap, Codex).
In a loop over a table the same holds for `break` and `continue`, and for a statement that binds
one of the loop's names. A forward callable that yields is a generator, which Django calls and
never runs; none of its calls counts.

Anything else fails the guard, so nothing it cannot follow passes unread: a call in another
form; a call under a condition, in a `try` or a `with`, after a statement that can return or
raise, or inside a function, class or lambda defined within the forward callable (called or
not: the guard does not trace calls); a call in a helper or in the reverse callable (which a
migrating grid never runs); and a forward callable that is not a module-level function.

It covers core's apps only, as the fingerprint guard does: a plugin's migrations are in the
plugin's repository.
"""

from __future__ import annotations

import ast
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


def _statement_call(stmt: ast.stmt) -> ast.Call | None:
    """The adapter call a statement is, when the statement is nothing but that call.

    Either the bare call, or the call with its report kept under one plain name.
    """
    if isinstance(stmt, ast.Expr) and _is_adapter_call(stmt.value):
        return stmt.value  # type: ignore[return-value]
    if (
        isinstance(stmt, ast.Assign)
        and len(stmt.targets) == 1
        and isinstance(stmt.targets[0], ast.Name)
        and _is_adapter_call(stmt.value)
    ):
        return stmt.value  # type: ignore[return-value]
    return None


_NESTED = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)


def _own(node: ast.AST) -> list[ast.AST]:
    """``node`` and everything in it that runs as part of it: not the body of a function, class or lambda it defines."""
    found: list[ast.AST] = []
    pending = [node]
    while pending:
        current = pending.pop()
        found.append(current)
        pending.extend(child for child in ast.iter_child_nodes(current) if not isinstance(child, _NESTED))
    return found


def _holds(stmt: ast.AST, *kinds: type) -> bool:
    return any(isinstance(node, kinds) for node in _own(stmt))


def _binds(stmt: ast.AST, names: list[str]) -> bool:
    """Whether a statement can bind one of ``names``: an assignment, a loop target, an import, a deletion."""
    for node in _own(stmt):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)) and node.id in names:
            return True
        if isinstance(node, ast.alias) and (node.asname or node.name.partition(".")[0]) in names:
            return True
        if isinstance(node, (ast.Global, ast.Nonlocal)) and set(node.names) & set(names):
            return True
    return False


def _adapter_calls(node: ast.AST) -> list[ast.Call]:
    return [n for n in ast.walk(node) if isinstance(n, ast.Call) and _is_adapter_call(n)]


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


def _forward_callables(tree: ast.Module) -> tuple[list[ast.FunctionDef], int]:
    """The functions a migration's ``operations`` run forwards, and how many it names that this guard cannot follow.

    ``operations`` is read from the ``Migration`` class: each ``RunPython(...)`` gives its forward
    callable as its first argument (or ``code=``). Only a module-level function named there is
    followed. The reverse callable, the second argument, is not run when a grid is migrated, so a
    call in it applies nothing.
    """
    functions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
    forwards: list[ast.FunctionDef] = []
    unfollowed = 0
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Migration"):
        for stmt in cls.body:
            targets = (
                stmt.targets
                if isinstance(stmt, ast.Assign)
                else [stmt.target]
                if isinstance(stmt, ast.AnnAssign)
                else []
            )
            if not any(isinstance(t, ast.Name) and t.id == "operations" for t in targets):
                continue
            for call in (n for n in ast.walk(stmt) if isinstance(n, ast.Call)):
                func = call.func
                name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
                if name != "RunPython":
                    continue
                code = call.args[0] if call.args else next((k.value for k in call.keywords if k.arg == "code"), None)
                if isinstance(code, ast.Name) and code.id in functions:
                    forwards.append(functions[code.id])
                else:
                    unfollowed += 1
    return forwards, unfollowed


def applied_in_source(source: str) -> tuple[set[tuple[str, int]], int]:
    """The (type, version) pairs a migration applies when it runs, and how many calls could not be counted.

    A call counts only inside a function the migration's ``operations`` run forwards. A call
    anywhere else (a helper nothing runs, the reverse callable) applies no version on a grid, and
    is returned among the uncounted so that it fails the guard: it reads as an applied version
    and is not one. So is a call whose type or version cannot be read, and a forward callable
    that is not a module-level function.
    """
    tree = ast.parse(source)
    tables = {
        node.targets[0].id: _literal(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
    }
    applied: set[tuple[str, int]] = set()
    forwards, uncounted = _forward_callables(tree)
    reached: set[int] = set()

    def read(call: ast.Call, bound: dict[str, Any]) -> tuple[str, int] | None:
        slug_node, version_node = _call_parts(call)
        slug, version = _value(slug_node, bound), _value(version_node, bound)
        if isinstance(slug, str) and isinstance(version, int) and not isinstance(version, bool):
            return slug, version
        return None

    for function in forwards:
        # Only a statement of the function's own body counts, and only one every run reaches:
        # the call itself as a statement, or a plain loop over a module-level table whose body
        # is that statement. A call under a condition, in a `try` or `with`, in a function, class
        # or lambda defined inside, or used as a value, is left unreached below: the guard cannot
        # say that Django runs it, so it does not count it.
        if any(_holds(stmt, ast.Yield, ast.YieldFrom, ast.Await) for stmt in function.body):
            continue  # a generator: Django calls it and its body never runs
        for stmt in function.body:
            call = _statement_call(stmt)
            if call is not None:
                reached.add(id(call))
                pair = read(call, {})
                if pair is None:
                    uncounted += 1
                else:
                    applied.add(pair)
                continue
            if _holds(stmt, ast.Return, ast.Raise):
                # This statement can leave the function, on every run or on some: an early
                # `return` under a condition, a `raise`, a handler that returns. Which runs go
                # on to the statements after it cannot be read from here, so none of their
                # calls counts (PR# 1715 - tap, Codex).
                break
            if not isinstance(stmt, ast.For) or stmt.orelse:
                continue
            rows = tables.get(stmt.iter.id, _UNREAD) if isinstance(stmt.iter, ast.Name) else _UNREAD
            names = (
                [t.id for t in stmt.target.elts if isinstance(t, ast.Name)]
                if isinstance(stmt.target, ast.Tuple)
                else []
            )
            calls = [c for c in (_statement_call(inner) for inner in stmt.body) if c is not None]
            others = [inner for inner in stmt.body if _statement_call(inner) is None]
            # Every statement of the loop is the call, or one that cannot skip a row (`break`,
            # `continue`), change what a later call is given (a loop name bound again), or hold a
            # call of its own in a form this guard does not read.
            if not calls or not isinstance(rows, (tuple, list)) or not names:
                continue
            if isinstance(stmt.target, ast.Tuple) and len(names) != len(stmt.target.elts):
                continue
            if any(
                _holds(inner, ast.Break, ast.Continue) or _binds(inner, names) or _adapter_calls(inner)
                for inner in others
            ) or any(_binds(inner, names) for inner in stmt.body if _statement_call(inner) is not None):
                continue
            if not rows or any(not isinstance(row, (tuple, list)) or len(row) != len(names) for row in rows):
                continue
            for call in calls:
                pairs = [read(call, dict(zip(names, row, strict=True))) for row in rows]
                reached.add(id(call))
                if all(pair is not None for pair in pairs):
                    applied.update(pair for pair in pairs if pair is not None)
                else:
                    uncounted += 1
    # A call no forward callable reaches applies nothing, however complete it reads.
    uncounted += sum(1 for call in _adapter_calls(tree) if id(call) not in reached)
    return applied, uncounted


def app_problems(owner: str, links: dict[str, Any], migrations: Path) -> list[str]:
    """Every step version of ``owner``'s chains that none of its migrations applies."""
    from tap_grid.version_links import Step

    applied: set[tuple[str, int]] = set()
    problems: list[str] = []
    for path in sorted(migrations.glob("[0-9]*.py")):
        found, uncounted = applied_in_source(path.read_text())
        applied |= found
        if uncounted:
            problems.append(
                f"{owner}/migrations/{path.name}: {uncounted} use(s) of {ADAPTER} this guard cannot count as "
                "applying a version: a call outside the function the migration's operations run forwards "
                "(RunPython's first argument), a forward callable that is not a module-level function, or a "
                "call whose type or version is not stated in it or in a module-level table it loops over"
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
    """Core's apps: each one's declared chains against its own migrations.

    The links are the ones the installed apps declared, read where core's own discovery leaves
    them (`tap_grid.version_links`), and the migrations are found from the app's configured path.
    Nothing is imported by a name this guard builds.
    """
    import sys

    from django.apps import apps

    from tap_grid import version_links
    from tap_grid.model_definition import core_states

    version_links.any_declared()  # core's discovery: every installed app's links module is loaded
    configs = {config.name: config for config in apps.get_app_configs()}
    problems: list[str] = []
    for owner in sorted(core_states()):
        module = sys.modules.get(f"{owner}.{version_links.LINKS_MODULE}")
        links = getattr(module, version_links.LINKS_NAME, None) if module is not None else None
        if not links:
            continue  # an app that declares no links has no version to apply
        config = configs.get(owner)
        if config is None:
            problems.append(f"{owner} declares model links and is not an installed app; its migrations cannot be read")
            continue
        problems.extend(app_problems(owner, links, Path(config.path) / "migrations"))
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
