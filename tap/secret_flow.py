"""Secret-flow scanner: where exception text or a secret-bearing field could carry a credential out.

Implements `req-tap-cares-secrets-masker-4` (tap_cares/specs/spec-tap-cares-secrets.md § Secret
Masker). The runtime masker scrubs log lines; this static check keeps core code from reopening the
paths the masker cannot see, the ones that write exception text to a record or hand a raw
exception to the task queue, which logs it and stores its text in its own table.

A function is IN SCOPE when its body holds secret material or runs plugin code that does:

- it calls a secret resolver (`resolve_secret`, `resolve_secret_envelope`, `load_secret_envelope`,
  `resolve_secrets`) or reads a `.secret_data` attribute; or
- it calls a plugin entry point: `.emit(...)`, `.on_abort(...)`, `.self_test(...)`, or
  `instance.run()` (a collector's run).

In such a function, inside an ``except ... as <name>`` handler, each of these is a finding:

- ``raw-reraise``: a bare ``raise``, or ``raise X from <name>``: the queue logs the original;
- ``logged-traceback``: ``logger.exception(...)``, or any logger call with ``exc_info=True``;
- ``unscrubbed-text``: any other use of ``<name>`` than ``type(<name>)``, ``isinstance(<name>, ...)``,
  ``getattr(<name>, ...)`` or an argument to a sanitizer (`safe_exception_text`,
  `redact_known_values`, `mask`).

Anywhere in first-party code, ``repr-field`` flags a dataclass field whose name says it holds
secret material (``secret``, ``token``, ``password``, ``credential``, ``private_key``,
``api_key``; not a ``*_ref``, ``*_kind`` or the like) and that sets no ``repr=False``, in a
class that defines no ``__repr__`` of its own.

A line carrying ``# TAP-SECRET-FLOW: <reason>`` is exempt: a reviewed promise that the text at
that site cannot hold a credential.

It misses flows across functions (a helper handed the exception from outside scope) and all code
outside the first-party roots; CodeQL's source model is the planned layer for the first, and the
runtime masker covers both at run time.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from tap.source_scan import ScopeStackVisitor, iter_parsed_sources, semantic_hash

EXEMPTION = "TAP-SECRET-FLOW:"
SECRET_RESOLVERS = frozenset({"resolve_secret", "resolve_secret_envelope", "load_secret_envelope", "resolve_secrets"})
PLUGIN_ENTRY_POINTS = frozenset({"emit", "on_abort", "self_test"})
SANITIZERS = frozenset({"safe_exception_text", "redact_known_values", "mask"})
NEUTRAL_CALLS = frozenset({"type", "isinstance", "getattr"})
_SENSITIVE = re.compile(r"secret|token|password|passwd|credential|private_?key|api_?key", re.IGNORECASE)
_NOT_MATERIAL = re.compile(
    r"(_ref|_refs|_kind|_kinds|_schema|_id|_ids|_path|_name|_names|_count|_at|_key_id|_scope|_source)$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class SecretFlowFinding:
    path: Path
    lineno: int
    qualname: str
    rule: str
    node_dump: str

    def anchor(self, repo_root: Path) -> str:
        return f"{self.path.relative_to(repo_root).as_posix()}::{self.qualname}::{self.rule}"

    def discriminator(self, repo_root: Path) -> str:
        return semantic_hash(
            self.path.relative_to(repo_root).as_posix(), self.qualname, "secret-flow", self.rule, self.node_dump
        )


def _call_name(call: ast.Call) -> str:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def in_scope(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for node in ast.walk(fn):
        if isinstance(node, ast.Attribute) and node.attr == "secret_data":
            return True
        if not isinstance(node, ast.Call):
            continue
        name = _call_name(node)
        if name in SECRET_RESOLVERS or name in PLUGIN_ENTRY_POINTS:
            return True
        func = node.func
        if (
            name == "run"
            and isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and func.value.id == "instance"
        ):
            return True
    return False


def _is_logger_call(call: ast.Call) -> bool:
    func = call.func
    return (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id in {"logger", "log", "logging"}
        and func.attr in {"debug", "info", "warning", "error", "critical", "exception", "log"}
    )


def _handler_findings(handler: ast.ExceptHandler) -> Iterable[tuple[str, ast.AST]]:
    name = handler.name
    allowed: set[int] = set()  # ids of Name nodes used in a sanitized or neutral position
    for node in ast.walk(handler):
        if isinstance(node, ast.Call) and (_call_name(node) in SANITIZERS or _call_name(node) in NEUTRAL_CALLS):
            for arg in node.args:
                for sub in ast.walk(arg) if _call_name(node) in SANITIZERS else [arg]:
                    if isinstance(sub, ast.Name):
                        allowed.add(id(sub))
    for node in ast.walk(handler):
        if isinstance(node, ast.Raise):
            if node.exc is None:
                yield "raw-reraise", node
            elif isinstance(node.cause, ast.Name) and node.cause.id == name:
                yield "raw-reraise", node
                if isinstance(node.cause, ast.Name):
                    allowed.add(id(node.cause))
        elif isinstance(node, ast.Call) and _is_logger_call(node):
            assert isinstance(node.func, ast.Attribute)
            if node.func.attr == "exception" or any(
                kw.arg == "exc_info" and not (isinstance(kw.value, ast.Constant) and kw.value.value is False)
                for kw in node.keywords
            ):
                yield "logged-traceback", node
    if name is None:
        return
    for node in ast.walk(handler):
        if (
            isinstance(node, ast.Name)
            and node.id == name
            and isinstance(node.ctx, ast.Load)
            and id(node) not in allowed
        ):
            yield "unscrubbed-text", node


class _Visitor(ScopeStackVisitor):
    def __init__(self, path: Path, lines: list[str]) -> None:
        super().__init__()
        self.path = path
        self.lines = lines
        self.findings: list[SecretFlowFinding] = []

    def _exempt(self, node: ast.AST) -> bool:
        first = getattr(node, "lineno", 0)
        last = getattr(node, "end_lineno", first) or first
        return any(EXEMPTION in self.lines[i - 1] for i in range(first, last + 1) if 0 < i <= len(self.lines))

    def _add(self, rule: str, node: ast.AST) -> None:
        if self._exempt(node):
            return
        self.findings.append(
            SecretFlowFinding(
                self.path,
                getattr(node, "lineno", 0),
                self.current_qualname(),
                rule,
                ast.dump(node, include_attributes=False),
            )
        )

    def _function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.scope_stack.append(node.name)
        if in_scope(node):
            seen: set[tuple[int, str]] = set()
            for handler in ast.walk(node):
                if isinstance(handler, ast.ExceptHandler):
                    for rule, sub in _handler_findings(handler):
                        if (id(sub), rule) not in seen:
                            seen.add((id(sub), rule))
                            self._add(rule, sub)
        for child in node.body:
            self.visit(child)
        self.scope_stack.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._function(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.scope_stack.append(node.name)
        if _is_dataclass(node) and not any(
            isinstance(item, ast.FunctionDef) and item.name == "__repr__" for item in node.body
        ):
            for item in node.body:
                if (
                    isinstance(item, ast.AnnAssign)
                    and isinstance(item.target, ast.Name)
                    and _SENSITIVE.search(item.target.id)
                    and not _NOT_MATERIAL.search(item.target.id)
                    and not item.target.id.isupper()
                    and "ClassVar" not in ast.unparse(item.annotation)
                    and not _repr_false(item.value)
                ):
                    self._add("repr-field", item)
        for child in node.body:
            self.visit(child)
        self.scope_stack.pop()


def _is_dataclass(node: ast.ClassDef) -> bool:
    for dec in node.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        if (isinstance(target, ast.Name) and target.id == "dataclass") or (
            isinstance(target, ast.Attribute) and target.attr == "dataclass"
        ):
            return True
    return False


def _repr_false(value: ast.expr | None) -> bool:
    return (
        isinstance(value, ast.Call)
        and _call_name(value) == "field"
        and any(
            kw.arg == "repr" and isinstance(kw.value, ast.Constant) and kw.value.value is False for kw in value.keywords
        )
    )


def _skip(path: Path) -> bool:
    parts = set(path.parts)
    return bool(parts & {"tests", "migrations"}) or path.name.startswith("test_")


def scan_secret_flow(roots: Iterable[Path]) -> list[SecretFlowFinding]:
    findings: list[SecretFlowFinding] = []
    for parsed in iter_parsed_sources(roots, skip=_skip):
        visitor = _Visitor(parsed.path, parsed.lines)
        visitor.visit(parsed.tree)
        findings.extend(visitor.findings)
    return findings
